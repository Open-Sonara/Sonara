"""What Sonara stores, sends and does (Phase 43, spec §58.25 to §58.31 and §58.45): datasets, pages and ready-made widgets about storage,
traffic, costs, acquisitions, automation, the server and one's own devices.

* Each dataset reads what another part of Sonara records (``services/metrics.py``, ``storage/metering.py``, ``storage/sizes.py``,
  ``storage/costs.py``, ``acquisition_log.py``, Flow's own runs) through that part's reader. Nothing is counted twice and
  nothing is stored here.
* They are administrative: each has the permission of the pages it belongs to, and API keys never read them. ``acquisition``
  and ``flow`` answer somebody without it about their own requests and workflows. ``devices`` is personal.
* **People and music are never combined** (the engine refuses it), and an answer names storage locations, providers, people and
  workflows, never a path, a bucket, a prefix, an address, a credential or what somebody called their device.
* Numbers start where recording started: before that they aren't known, not 0.
"""
