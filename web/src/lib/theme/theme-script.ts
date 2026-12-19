export const THEME_STORAGE_KEY = "sonara.theme";
export const ACCENT_STORAGE_KEY = "sonara.accent";
/**
 * Phase 25: the chosen theme's variables per mode, radius and font key; Phase 26 (cache v2) adds the components'
 * data attributes and variables and the background images (see `buildThemeCache`).
 */
export const THEME_VARS_STORAGE_KEY = "sonara.theme-vars";

/**
 * Read by people without an account, who set no theme here: there the device says whether it's light or dark (Phase 43).
 * Everywhere else the app starts dark.
 */
export const DEVICE_THEME_PAGE = "/shared";

/**
 * Runs synchronously in <head> before first paint so the cached theme, accent, installed theme and components
 * (mirrored from the user's server-side preferences) apply without a flash. Keep it dependency-free and wrapped in
 * try/catch. The font stacks match `FONT_STACKS` in themes.ts; the variable names match `COMPONENT_VARIABLES`.
 */
export const THEME_SCRIPT = `(function(){try{
var d=document.documentElement,s=window.localStorage;
var t=s.getItem("${THEME_STORAGE_KEY}")||(window.location.pathname==="${DEVICE_THEME_PAGE}"?"system":"dark");
var r=t==="system"?(window.matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"):(t==="light"?"light":"dark");
d.classList.toggle("dark",r==="dark");d.setAttribute("data-theme",r);d.style.colorScheme=r;
var a=s.getItem("${ACCENT_STORAGE_KEY}");
if(a&&/^#[0-9a-f]{6}$/i.test(a)){
var n=parseInt(a.slice(1),16),c=[(n>>16)&255,(n>>8)&255,n&255].map(function(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)});
var L=0.2126*c[0]+0.7152*c[1]+0.0722*c[2],dk=(L+0.05)/(0.0039+0.05),wh=1.05/(L+0.05);
d.style.setProperty("--brand",a);d.style.setProperty("--brand-foreground",dk>=wh?"#0b0d10":"#ffffff");
}
var x=JSON.parse(s.getItem("${THEME_VARS_STORAGE_KEY}")||"null");
if(x&&x.v===2&&x.modes){
var at=x.attrs||{};for(var an in at){if(/^data-[a-z-]+$/.test(an)&&typeof at[an]==="string"&&/^[a-z0-9_.-]{1,24}$/.test(at[an]))d.setAttribute(an,at[an]);}
var cv=x.cvars||{},ok={"--card-art-radius":1,"--bg-angle":1,"--ui-scale":1,"--heading-font":1,"--heading-weight":1,"--icon-stroke":1};
for(var vn in cv){if(ok[vn]===1&&typeof cv[vn]==="string"&&/^[^;{}<>]{1,300}$/.test(cv[vn]))d.style.setProperty(vn,cv[vn]);}
var m=x.modes[r];
if(m){for(var k in m){if(/^--[a-z-]+$/.test(k)&&/^#[0-9a-f]{6}$/i.test(m[k]))d.style.setProperty(k,m[k]);}}
if(typeof x.radius==="number"&&x.radius>=0&&x.radius<=24)d.style.setProperty("--radius",Math.round(x.radius)+"px");
var f={serif:'ui-serif, "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, Cambria, "Times New Roman", serif',mono:'var(--font-geist-mono), ui-monospace, "SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace',rounded:'ui-rounded, "SF Pro Rounded", "Hiragino Maru Gothic ProN", Quicksand, Nunito, "Varela Round", var(--font-geist-sans), system-ui, sans-serif'}[x.font];
if(typeof f==="string")d.style.fontFamily=f;
}}catch(e){}})();`;
