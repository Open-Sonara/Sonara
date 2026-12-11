"""Owner: B3 (annotation, playback state, playlists, queue, bookmarks, unsupported). Methods (decisions.md §8 B3): the
methods Sonara doesn't support, registered so apps get a clear answer (HTTP 200): empty lists for getPodcasts,
getNewestPodcasts, getInternetRadioStations, getShares, getChatMessages, getVideos; code 50 for createShare,
updateShare, deleteShare, jukeboxControl; code 0 with a message for createUser, updateUser, deleteUser,
changePassword, podcast and radio changes, addChatMessage, getVideoInfo, hls, getCaptions, getPodcastEpisode,
getSonicSimilarTracks, findSonicPath, getTranscodeDecision, getTranscodeStream, refreshPodcasts,
downloadPodcastEpisode.

Register handlers with ``@method("name")`` from ``sonara.api.subsonic.registry`` (see contracts.md).
"""

from __future__ import annotations
