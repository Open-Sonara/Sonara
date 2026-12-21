"""Embeddable Now Playing widgets: tokens, appearance options and the SVG, PNG, HTML and script renderers.

A widget token (``wgt_…``) is a public identifier for one widget. It reads only what the user made public in
their profile and nothing else, and can be revoked at any time. Embedding can be limited to listed domains:
the HTML widget sends a ``frame-ancestors`` policy and the JSON/event endpoints answer CORS only for those
origins. SVG and PNG images can't be limited by domain (image requests often carry no origin).
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
import secrets
import uuid
from datetime import timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Artwork, User, WidgetToken
from sonara.services import connections, now_playing

PREFIX = "wgt_"
KIND = "now_playing"  # statistics cards have tokens of their own (``insights/embeds.py``): neither opens the other
MAX_WIDGETS = 20
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_DOMAIN = re.compile(r"^(\*\.)?([a-z0-9-]+\.)+[a-z]{2,63}$|^localhost(:\d+)?$")
FONTS = {"system": "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif", "serif": "Georgia, 'Times New Roman', serif",
         "mono": "ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace", "rounded": "'Nunito', 'Varela Round', system-ui, sans-serif"}  # fmt: skip


class WidgetOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light"] = "dark"
    background: str | None = None
    transparent: bool = False
    accent: str = "#8b5cf6"
    radius: int = Field(default=12, ge=0, le=32)
    layout: Literal["compact", "expanded"] = "expanded"
    font: Literal["system", "serif", "mono", "rounded"] = "system"
    show_artwork: bool = True
    show_progress: bool = True
    show_artist: bool = True
    show_album: bool = True
    show_duration: bool = True
    when_idle: Literal["last_played", "message", "hide"] = "last_played"
    idle_message: str = Field(default="Not playing right now", max_length=80)
    link_back: bool = False

    @field_validator("background", "accent")
    @classmethod
    def _color(cls, value: str | None) -> str | None:
        if value is not None and not _HEX.match(value):
            raise ValueError("use a #rrggbb color")
        return value.lower() if value else value


def options_of(widget: WidgetToken) -> WidgetOptions:
    try:
        return WidgetOptions.model_validate(widget.options or {})
    except ValidationError:
        return WidgetOptions()


def domains(values: list[str]) -> list[str]:
    cleaned = []
    for raw in values:
        value = raw.strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/")
        if not value:
            continue
        if not _DOMAIN.match(value):
            raise ValidationFailed({"allowed_domains": [f"“{raw}” is not a domain name"]})
        cleaned.append(value)
    return list(dict.fromkeys(cleaned))[:20]


# --- tokens ---------------------------------------------------------------------------------------------------------


def hashed(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def create(
    db: Session, user: User, *, name: str, options: dict[str, Any], allowed_domains: list[str]
) -> tuple[WidgetToken, str]:
    count = len(
        db.scalars(
            select(WidgetToken.id).where(
                WidgetToken.user_id == user.id, WidgetToken.kind == KIND, WidgetToken.revoked_at.is_(None)
            )
        ).all()
    )
    if count >= MAX_WIDGETS:
        raise ValidationFailed({"name": [f"you can have at most {MAX_WIDGETS} widgets"]})
    try:
        opts = WidgetOptions.model_validate(options)
    except ValidationError as exc:
        raise ValidationFailed({"options": [str(e["msg"]) for e in exc.errors()]}) from exc
    token = PREFIX + secrets.token_urlsafe(24)
    from sonara.core.crypto import encrypt_secret

    widget = WidgetToken(user_id=user.id, name=name.strip()[:100] or "Now Playing", token_hash=hashed(token),
                         token_encrypted=encrypt_secret(token),
                         prefix=token[:10], options=opts.model_dump(), allowed_domains=domains(allowed_domains))  # fmt: skip
    db.add(widget)
    db.flush()
    return widget, token


def token_of(widget: WidgetToken) -> str | None:
    """The widget's token for its owner (None for revoked widgets)."""
    from sonara.core.crypto import CredentialDecryptionError, decrypt_secret

    if widget.token_encrypted is None or widget.revoked_at is not None:
        return None
    try:
        return decrypt_secret(widget.token_encrypted)
    except CredentialDecryptionError:
        return None


def own(db: Session, user: User, widget_id: uuid.UUID) -> WidgetToken:
    widget = db.get(WidgetToken, widget_id)
    if widget is None or widget.user_id != user.id or widget.kind != KIND:
        raise NotFound("Widget not found.")
    return widget


def update_widget(db: Session, widget: WidgetToken, *, name: str | None, options: dict[str, Any] | None,
                  allowed_domains: list[str] | None) -> WidgetToken:  # fmt: skip
    if name is not None:
        widget.name = name.strip()[:100] or widget.name
    if options is not None:
        try:
            widget.options = WidgetOptions.model_validate(options).model_dump()
        except ValidationError as exc:
            raise ValidationFailed({"options": [str(e["msg"]) for e in exc.errors()]}) from exc
    if allowed_domains is not None:
        widget.allowed_domains = domains(allowed_domains)
    db.flush()
    return widget


def list_for(db: Session, user: User) -> list[WidgetToken]:
    return list(
        db.scalars(
            select(WidgetToken)
            .where(WidgetToken.user_id == user.id, WidgetToken.kind == KIND)
            .order_by(WidgetToken.created_at.desc())
        )
    )


def revoke(db: Session, widget: WidgetToken) -> bool:
    """Revoke an active widget; one that is already revoked is deleted (returns False)."""
    if widget.revoked_at is not None:
        db.delete(widget)
        db.flush()
        return False
    widget.revoked_at = utcnow()
    db.flush()
    connections.recheck(db, widget.user_id)
    return True


def resolve(db: Session, token: str) -> WidgetToken:
    widget = (
        db.scalar(
            select(WidgetToken).where(WidgetToken.token_hash == hashed(token), WidgetToken.kind == KIND)
        )
        if token.startswith(PREFIX)
        else None
    )
    user = db.get(User, widget.user_id) if widget is not None else None
    now = utcnow()
    ended = widget is not None and (
        widget.revoked_at is not None or (widget.expires_at is not None and widget.expires_at <= now)
    )
    if widget is None or ended or user is None or not user.is_active:
        raise NotFound("Widget not found.")
    if widget.last_used_at is None or now - widget.last_used_at > timedelta(minutes=5):
        db.execute(update(WidgetToken).where(WidgetToken.id == widget.id).values(last_used_at=now))
    return widget


def origin_allowed(widget: WidgetToken, origin: str | None) -> bool:
    if not widget.allowed_domains:
        return True
    if not origin:
        return False
    host = re.sub(r"^[a-z]+://", "", origin.lower()).split("/", 1)[0]
    bare = host.split(":", 1)[0]
    for domain in widget.allowed_domains:
        if domain.startswith("*."):
            if bare.endswith(domain[1:]) or bare == domain[2:]:
                return True
        elif host == domain or bare == domain:
            return True
    return False


def frame_ancestors(widget: WidgetToken) -> str:
    if not widget.allowed_domains:
        return "frame-ancestors *"
    sources = " ".join(
        f"https://{d} http://{d}" if d.startswith("localhost") else f"https://{d}"
        for d in widget.allowed_domains
    )
    return f"frame-ancestors 'self' {sources}"


# --- data ---------------------------------------------------------------------------------------------------------


def data(db: Session, widget: WidgetToken) -> dict[str, Any]:
    """What every widget format shows: public Now Playing, or the last public play when idle."""
    user = db.get(User, widget.user_id)
    assert user is not None
    row = now_playing.profile(db, user.id)
    opts = options_of(widget)
    current = now_playing.now_playing(db, user, public=True, row=row)
    last = None
    if not current["playing"] and current["track"] is None and opts.when_idle == "last_played":
        recent = now_playing.recently_played(db, user, public=True, row=row, limit=1)
        last = recent[0] if recent else None
    return {"now_playing": current, "last_played": last, "options": opts.model_dump()}


def _artwork_data_uri(db: Session, url: str | None) -> str | None:
    """Inline the (small) cover so the SVG works inside <img> tags, which can't load other files."""
    from sonara.services.library import artwork as artwork_service

    if not url:
        return None
    match = re.search(r"/artwork/([0-9a-f-]{36})", url)
    if not match:
        return None
    art = db.get(Artwork, uuid.UUID(match[1]))
    if art is None:
        return None
    path, media_type = artwork_service.resolve_file(art, 128)
    try:
        return f"data:{media_type};base64,{base64.b64encode(path.read_bytes()).decode()}"
    except OSError:
        return None


def _shown(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    current = payload["now_playing"]
    if current["track"] is not None:
        return current["track"], current["status"]
    if payload.get("last_played"):
        return payload["last_played"]["track"], "last_played"
    return None, "idle"


def _colors(opts: WidgetOptions) -> tuple[str, str, str]:
    background = (
        "none"
        if opts.transparent
        else (opts.background or ("#111111" if opts.theme == "dark" else "#ffffff"))
    )
    text = "#f5f5f5" if opts.theme == "dark" else "#111111"
    muted = "#a3a3a3" if opts.theme == "dark" else "#555555"
    return background, text, muted


def _fmt(ms: int | None) -> str:
    if not ms:
        return ""
    seconds = ms // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


def svg(db: Session, payload: dict[str, Any]) -> str:
    opts = WidgetOptions.model_validate(payload["options"])
    track, state = _shown(payload)
    compact = opts.layout == "compact"
    width, height = (360, 72) if compact else (480, 128)
    background, text, muted = _colors(opts)
    art = opts.show_artwork and track is not None and track.get("album")
    art_size = height - 16
    x = 8 + art_size + 12 if art else 16
    esc = html.escape
    font = esc(FONTS[opts.font], quote=True)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Now playing">',
             f'<rect width="{width}" height="{height}" rx="{opts.radius}" fill="{background}"/>']  # fmt: skip
    if track is None:
        if opts.when_idle == "hide":
            return parts[0] + "</svg>"
        parts.append(
            f'<text x="16" y="{height / 2 + 5}" fill="{muted}" font-family="{font}" font-size="14">{esc(opts.idle_message)}</text>'
        )
        return "".join(parts) + "</svg>"
    if art:
        uri = _artwork_data_uri(db, (track.get("album") or {}).get("artwork_url"))
        if uri:
            parts.append(f'<clipPath id="c"><rect x="8" y="8" width="{art_size}" height="{art_size}" rx="{max(0, opts.radius - 4)}"/></clipPath>'
                         f'<image href="{uri}" x="8" y="8" width="{art_size}" height="{art_size}" clip-path="url(#c)" preserveAspectRatio="xMidYMid slice"/>')  # fmt: skip
    label = {"playing": "NOW PLAYING", "paused": "PAUSED", "last_played": "LAST PLAYED"}.get(state, "")
    y = 24 if compact else 32
    if not compact:
        parts.append(
            f'<text x="{x}" y="{y}" fill="{opts.accent}" font-family="{font}" font-size="11" font-weight="700" letter-spacing="1">{label}</text>'
        )
        y += 24
    parts.append(
        f'<text x="{x}" y="{y}" fill="{text}" font-family="{font}" font-size="{15 if compact else 18}" font-weight="600">{esc(track["title"][:60])}</text>'
    )
    lines = []
    if opts.show_artist and track.get("artists"):
        lines.append(", ".join(a["name"] for a in track["artists"]))
    if opts.show_album and track.get("album") and not compact:
        lines.append(track["album"]["name"])
    if lines:
        y += 20
        parts.append(
            f'<text x="{x}" y="{y}" fill="{muted}" font-family="{font}" font-size="13">{esc(" · ".join(lines)[:80])}</text>'
        )
    current = payload["now_playing"]
    if opts.show_progress and current.get("playback") and track.get("duration_ms") and not compact:
        bar = width - x - 16
        done = min(1.0, (current["playback"]["position_ms"] or 0) / track["duration_ms"])
        parts.append(f'<rect x="{x}" y="{height - 22}" width="{bar}" height="4" rx="2" fill="{muted}" opacity="0.35"/>'
                     f'<rect x="{x}" y="{height - 22}" width="{bar * done:.1f}" height="4" rx="2" fill="{opts.accent}"/>')  # fmt: skip
    if opts.show_duration and track.get("duration_ms") and not compact:
        parts.append(
            f'<text x="{width - 16}" y="{height - 30}" fill="{muted}" font-family="{font}" font-size="11" text-anchor="end">{_fmt(track["duration_ms"])}</text>'
        )
    return "".join(parts) + "</svg>"


def png(db: Session, payload: dict[str, Any]) -> bytes:
    """A static snapshot (for places that don't show SVG). Names are drawn with the fonts of this server."""
    from PIL import Image

    from sonara.services.insights.render.fonts import BOLD, REGULAR, font_set
    from sonara.services.insights.render.scene import write

    opts = WidgetOptions.model_validate(payload["options"])
    track, state = _shown(payload)
    compact = opts.layout == "compact"
    width, height = (720, 144) if compact else (960, 256)  # twice the SVG size, for sharp text
    background, text, muted = _colors(opts)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0) if background == "none" else background)
    fonts = font_set()

    def line(x: int, top: int, value: str, size: int, color: str, weight: int = REGULAR) -> None:
        shown = fonts.fit(value, size, width - 32 - x, weight)
        write(image, fonts.shape(shown, weight), x, top + size * 0.95, size, color)

    x = 32
    if track is None:
        if opts.when_idle != "hide":
            line(32, height // 2 - 16, opts.idle_message, 28, muted)
    else:
        if opts.show_artwork:
            uri = _artwork_data_uri(db, (track.get("album") or {}).get("artwork_url"))
            if uri:
                art = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))).convert("RGBA")
                size = height - 32
                image.paste(art.resize((size, size)), (16, 16))
                x = 16 + size + 24
        label = {"playing": "NOW PLAYING", "paused": "PAUSED", "last_played": "LAST PLAYED"}.get(state, "")
        y = 24
        if not compact:
            line(x, y, label, 22, opts.accent, BOLD)
            y += 44
        line(x, y, track["title"], 30 if compact else 36, text, BOLD)
        y += 44 if compact else 52
        if opts.show_artist and track.get("artists"):
            line(x, y, ", ".join(a["name"] for a in track["artists"]), 24, muted)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def html_page(token: str, payload: dict[str, Any], *, api_base: str) -> str:
    """A self-contained page for iframes and OBS browser sources. It follows playback live over server-sent events
    (``/public/widgets/<token>/events``) and only polls the JSON, every 15 seconds, while that stream is down
    (browsers without EventSource, proxies that block streams)."""
    opts = WidgetOptions.model_validate(payload["options"])
    background, text, muted = _colors(opts)
    config = json.dumps({"json": f"{api_base}/public/widgets/{token}.json",
                         "events": f"{api_base}/public/widgets/{token}/events", "options": opts.model_dump()})  # fmt: skip
    initial = json.dumps(payload).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Now playing</title>
<style>
html,body{{margin:0;background:{"transparent" if opts.transparent else background};color:{text};font-family:{FONTS[opts.font]}}}
.w{{display:flex;gap:12px;align-items:center;padding:8px;border-radius:{opts.radius}px;background:{"transparent" if opts.transparent else background};box-sizing:border-box;max-width:{480 if opts.layout == "expanded" else 360}px}}
.a{{width:{112 if opts.layout == "expanded" else 56}px;height:{112 if opts.layout == "expanded" else 56}px;border-radius:{max(0, opts.radius - 4)}px;object-fit:cover;flex:none}}
.l{{color:{opts.accent};font-size:11px;font-weight:700;letter-spacing:1px}}.t{{font-weight:600;font-size:{18 if opts.layout == "expanded" else 15}px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.s{{color:{muted};font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.b{{height:4px;border-radius:2px;background:{muted}55;margin-top:8px}}
.b>i{{display:block;height:100%;border-radius:2px;background:{opts.accent}}}.m{{min-width:0;flex:1}}a{{color:inherit;text-decoration:none}}
@media (prefers-reduced-motion:no-preference){{.b>i{{transition:width 1s linear}}}}
</style></head><body><div id="w" class="w" aria-live="polite"></div>
<script>
const C={config};let D={initial};
function esc(s){{return String(s??"").replace(/[&<>"']/g,c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c])}}
function render(){{const o=C.options,n=D.now_playing,t=n.track||(D.last_played&&D.last_played.track),w=document.getElementById("w");
if(!t){{w.style.display=o.when_idle==="hide"?"none":"flex";w.innerHTML=o.when_idle==="hide"?"":'<div class="s">'+esc(o.idle_message)+'</div>';return}}
w.style.display="flex";const st=n.track?(n.playing?"NOW PLAYING":"PAUSED"):"LAST PLAYED";
let pos=0;if(n.playback&&t.duration_ms){{pos=n.playback.position_ms+(n.playing?Date.now()-Date.parse(n.playback.updated_at):0);pos=Math.min(pos,t.duration_ms)}}
const art=o.show_artwork&&t.album&&t.album.artwork_url?'<img class="a" alt="" src="'+esc(t.album.artwork_url)+'">':"";
const sub=[o.show_artist?t.artists.map(a=>a.name).join(", "):"",o.show_album&&t.album&&o.layout==="expanded"?t.album.name:""].filter(Boolean).join(" · ");
const bar=o.show_progress&&n.playback&&t.duration_ms&&o.layout==="expanded"?'<div class="b"><i style="width:'+(100*pos/t.duration_ms).toFixed(2)+'%"></i></div>':"";
w.innerHTML=art+'<div class="m">'+(o.layout==="expanded"?'<div class="l">'+st+'</div>':"")+'<div class="t">'+esc(t.title)+'</div>'+(sub?'<div class="s">'+esc(sub)+'</div>':"")+bar+'</div>'}}
async function refresh(){{try{{const r=await fetch(C.json,{{cache:"no-store"}});if(r.ok)D=await r.json()}}catch(e){{}}render()}}
let P=null;function poll(on){{if(on&&!P){{P=setInterval(refresh,15000);refresh()}}else if(!on&&P){{clearInterval(P);P=null}}}}
function live(){{if(!window.EventSource){{poll(true);return}}const es=new EventSource(C.events);
const take=e=>{{try{{D=JSON.parse(e.data);render()}}catch(x){{}}}};es.addEventListener("snapshot",take);es.addEventListener("now_playing",take);
es.onopen=()=>poll(false);es.onerror=()=>{{poll(true);if(es.readyState===2){{setTimeout(live,30000)}}}}}}
render();live();setInterval(render,1000);
</script></body></html>"""


def script(token: str, *, api_base: str) -> str:
    """``<script src=…/widget.js data-sonara-widget>`` puts the widget iframe where the script tag is."""
    src = json.dumps(f"{api_base}/public/widgets/{token}.html")
    return f"""(function(){{var s=document.currentScript;var f=document.createElement("iframe");f.src={src};
f.title="Now playing";f.loading="lazy";f.style.border="0";f.style.width=s.getAttribute("data-width")||"480px";
f.style.height=s.getAttribute("data-height")||"128px";f.style.background="transparent";f.setAttribute("allowtransparency","true");
var t=s.getAttribute("data-target");var el=t&&document.querySelector(t);(el||s.parentNode).insertBefore(f,el?null:s);}})();"""
