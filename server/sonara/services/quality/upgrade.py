"""QL: the safe quality upgrade pipeline (§52.19, §52.20, §52.43) as an ``upgrade`` job (``quality_jobs``, job key
``base.track_key(track_id)``: one active upgrade or rollback per track).

Steps (``JOB_STEPS``; ``jobs.set_step`` writes ``intent`` before each irreversible part so ``jobs.reconcile`` resumes
or undoes after a crash): ``validating`` → ``acquiring`` (a download job with origin kind ``quality_upgrade`` through
the existing acquisition engine: permissions, authorized sources and the shared limiter intact; it lands in staging and
returns here via :func:`on_download_finished`, never ``track.imported``) → ``staged`` → ``verifying`` (QA
``integrity.verify_staged``, ``full_decode``) → ``analyzing`` (QA ``analysis.analyze_path``) → ``matching`` (QU
``verify.staged``) → ``comparing`` (QP ``improve.compare``) → ``awaiting_approval`` (when required; job ``waiting``,
``waiting_for`` "approval") → ``backing_up`` (``backups.create``; none configured → ``waiting_for``
"backup_location") → ``registering`` (``assets.attach_file``) → ``switching`` (``assets.promote``, ``assets.retire``)
→ ``refreshing`` (QS ``variants.on_promotion``) → ``finishing`` (retention, history ``asset_replaced`` with
``verified`` true, ``quality.upgrade_completed``). ``undoing`` on cancel or failure after a change. A failure leaves
the current asset and every link exactly as before; outages pause or defer, never count as corruption.

Strategies (``settings.replacement`` of the effective profile, or the server's ``replacement_default``):
:data:`STRATEGIES`. ``replace_without_backup`` only when ``replace_without_backup_allowed``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import DownloadJob, QualityJob, QualityUpgradeCandidate, User

STRATEGIES = ("keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup", "never_replace",
              "replace_without_backup")  # fmt: skip
# The download job origin kind an upgrade's acquisition carries (acquisition branches on it).
ORIGIN_KIND = "quality_upgrade"


def start(db: Session, candidate: QualityUpgradeCandidate, *, user: User | None, strategy: str | None = None,
          origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Start (or return the active) upgrade job for an approved candidate. ``user`` None: an automatic upgrade
    (``auto_upgrade_enabled``, counted against the shared automatic-acquisition limiter). Raises ``QualityConflict``
    (reason ``track_busy``) when another upgrade or rollback of the track is active. History ``upgrade_started``;
    ``quality.upgrade_started``."""
    not_built("Quality upgrades")


def cancel(db: Session, user: User, candidate_id: uuid.UUID) -> QualityJob:
    """Cancel the candidate's active upgrade (``POST /quality/upgrades/{id}/cancel``; undoing what it started);
    history ``upgrade_cancelled``. 409 when no upgrade of it is active."""
    not_built("Quality upgrades")


def on_download_finished(db: Session, download: DownloadJob) -> None:
    """Called by acquisition for a download job with origin kind :data:`ORIGIN_KIND` instead of ingesting: hand the
    staged file back to its upgrade job (``staged``) or fail it."""
    not_built("Quality upgrades")


__all__ = ["ORIGIN_KIND", "STRATEGIES", "cancel", "on_download_finished", "start"]
