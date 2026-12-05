"""Structured outputs the LLM must produce (validated with pydantic before anything uses them)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ResearchPlan(BaseModel):
    diagnosis: str = Field(description="What makes this query slow, from the plan and stats (2-3 sentences)")
    search_queries: list[str] = Field(min_length=1, max_length=3,
                                      description="Short keyword searches for the PostgreSQL docs snapshot")
    catalog_facts: list[str] = Field(default_factory=list, max_length=6,
                                     description="IDs of catalog facts to fetch, chosen from the list provided")


class GradedItem(BaseModel):
    id: str
    relevance: int = Field(ge=0, le=2, description="0 = irrelevant, 1 = somewhat useful, 2 = directly needed")
    why: str = Field(max_length=160, description="One short reason")


class Grade(BaseModel):
    items: list[GradedItem]
    sufficient: bool = Field(description="True if the relevant items are enough to choose and justify a fix")
    missing: str = Field(default="", description="What knowledge is still missing, if any")
    next_queries: list[str] = Field(default_factory=list, max_length=3,
                                    description="New searches to run if not sufficient")


class Rewrite(BaseModel):
    kind: Literal["date_range", "not_in_to_not_exists", "scalar_subquery_to_left_join"]
    sql: str = Field(description="The complete rewritten SELECT")


class Expectation(BaseModel):
    uses_index: str | None = Field(default=None, description="Name of the new index the planner should use, if any")
    plan_node: str | None = Field(default=None, description="Expected scan node, e.g. 'Index Scan', 'Index Only Scan'")
    min_speedup: float = Field(ge=1.0, description="Speedup you expect (baseline / candidate)")


class Citation(BaseModel):
    id: str = Field(description="ID of a retrieved item (docs chunk or catalog fact)")
    claim: str = Field(description="The specific statement this source supports")


class Candidate(BaseModel):
    diagnosis_of_previous_failure: str = Field(default="", description="Empty on the first attempt")
    hypothesis: str = Field(description="Why this change should make the query faster without changing results")
    indexes: list[str] = Field(default_factory=list, max_length=2,
                               description="0-2 plain B-tree CREATE INDEX statements, names starting with qp_")
    rewrite: Rewrite | None = None
    expected: Expectation
    citations: list[Citation] = Field(default_factory=list, max_length=6)


class Reflection(BaseModel):
    mismatch: str = Field(description="What happened that the plan did not expect")
    lesson: str = Field(description="One-sentence lesson to remember for this table")
    search_queries: list[str] = Field(default_factory=list, max_length=2,
                                      description="Docs searches that would help the next attempt (may be empty)")


# Constrained decoding for the local model (Ollama `format`): the same shapes, but each index entry must be a full
# CREATE INDEX statement. Small models otherwise return a bare index name (seen with nemotron-3.5-lightning and gemma4:e4b);
# the validator would block it, but the grammar prevents it. The cloud model gets the plain schema.
INDEX_STATEMENT_PATTERN = (r"^CREATE INDEX qp_[a-z0-9_]{1,55} ON (public\.)?[a-z_]+( USING btree)? ?\([^;]+\)"
                           r"( WHERE [^;]+)?$")


def local_format(schema: type[BaseModel]) -> dict:
    shape = schema.model_json_schema()
    if schema is Candidate:
        shape["properties"]["indexes"]["items"] = {"type": "string", "pattern": INDEX_STATEMENT_PATTERN}
    return shape
