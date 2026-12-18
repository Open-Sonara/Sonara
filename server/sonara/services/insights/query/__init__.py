"""Asking Insights questions: the query schema, the datasets and the engine (decisions §8).

::

    from sonara.services.insights import query

    answer = query.run(db, user, query.InsightsQuery(dataset="listening", metrics=["plays"], dimensions=["artist"]))

``datasets.py`` says how to write one; ``engine.py`` what is done for every one of them.
"""

from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    READ,
    Coverage,
    Dataset,
    Dimension,
    Field,
    Item,
    Items,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    register,
)
from sonara.services.insights.query.engine import (
    answer,
    available,
    check,
    context,
    forget,
    items,
    prepare,
    read_only,
    run,
)
from sonara.services.insights.query.schema import (
    CompareRequest,
    InsightsQuery,
    ItemsRequest,
    Period,
    Sort,
    parse,
)

__all__ = [
    "READ",
    "CompareRequest",
    "Context",
    "Coverage",
    "Dataset",
    "Dimension",
    "Field",
    "InsightsQuery",
    "Item",
    "Items",
    "ItemsRequest",
    "Label",
    "Metric",
    "Period",
    "Plan",
    "Row",
    "Sort",
    "Table",
    "answer",
    "available",
    "check",
    "context",
    "forget",
    "items",
    "parse",
    "prepare",
    "read_only",
    "register",
    "run",
]
