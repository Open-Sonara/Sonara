"""The pages about storage, traffic, costs, downloads, automation and the server (spec §58.25 to §58.31, §58.45).

Each module has ``page(ctx, …) -> dict``: a :class:`~sonara.services.insights.infrastructure.sections.Page` of sections, most of
them questions to the datasets of this package, so a chart can be opened, changed and saved. What isn't a question (how full
a disk is, what is waiting now) is said in plain fields. Shapes: ``schemas/insights_infrastructure.py``."""
