"""Scrobbling: a person's plays go to their own ListenBrainz (or a compatible server such as Maloja) and Last.fm
accounts. Independent of Insights, and of Sonara keeping a history at all. Off until someone connects an account.

``registry``   the services, their rules and the sentences for every reason
``config``     the server's ``scrobbling`` settings group
``accounts``   connecting, switches, status, disconnecting
``queue``      what goes into the queue (:func:`enqueue` is the one call in the playback path) and out of it again
``sender``     sending, waiting, finding out what arrived (Celery: ``worker/tasks_scrobble.py``)
``returning``  recognizing sent plays when Migration reads them back
``clients``    the two protocols

The playback path uses this package's own names and nothing else of it.
"""

from sonara.services.scrobble.queue import Play, enqueue, export, history_deleted, loved, tracks_forgotten

__all__ = ["Play", "enqueue", "export", "history_deleted", "loved", "tracks_forgotten"]
