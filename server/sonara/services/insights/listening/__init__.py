"""Sonara Insights: listening (decisions §10): the datasets ``listening`` and ``sessions`` and the pages made of them.

* ``facets.py`` names what listening can be grouped and filtered by, and how each is read.
* ``reading.py`` turns a question's filters into what the history reader understands (``timemachine.spread``).
* ``dataset.py`` is the dataset ``listening`` (``counting.py``, ``measures.py``), ``sittings.py`` the dataset ``sessions``.
* ``asking.py`` is what the pages have in common. The pages: ``overview.py``, ``rankings.py``, ``heatmaps.py``, ``plays.py`` (the
  history), ``session_pages.py``, ``artists.py``, ``albums.py``, ``tracks.py`` (``lives.py``: what is known of one of them in all
  the time), and the listening sections of the comparison of periods (``comparing.py``).
* ``presets.py`` has the widgets a person can add to a dashboard.
"""
