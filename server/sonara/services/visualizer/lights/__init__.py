"""Lights that follow the music (Phase 44, spec §59.31): WLED, Home Assistant, Philips Hue and OpenRGB, driven by the server.
Off until an administrator turns ``visualizer.lights_enabled`` on and enters a device; nothing is ever looked for on the
network.

How it works, from the lamp to the person:

* ``network``: the only way out: which addresses may be reached, the checked address is the one that is used, HTTP, UDP, TCP
  and certificates.
* ``adapters``: one per kind of device behind one interface (``adapters/base.py``): what is there, what it looked like before,
  the newest colors at the pace the device takes, and back to how it was.
* ``options``: what an administrator says about a device (zones, caps) and what a person chooses.
* ``feed``: what plays and how it sounds, from the player's newest frame, the stored analysis, or neither.
* ``mapping``, ``guard``: sound and colors to what each zone shows, never with more than three noticeable changes a second.
* ``session``: one person's lights while they're on. ``runtime``: the sessions of this process, in a thread of their own, and the
  messages between processes. ``store``: what of it is kept in the database.
* ``service``: everything routes and Sonara Flow call.

Newest values only: nothing here keeps a queue, so lamps never play what is over.
"""
