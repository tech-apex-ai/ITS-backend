"""Convert between persistence rows and domain entities (both directions).

Layout JSON (kg_drafts.layout, kg_version_layouts) uses the contract's own shape:
    {"positions": {"<node uuid>": {"x": .., "y": ..}}, "viewport": {"x", "y", "zoom"}}
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from app.domain_model.kg_draft.entities import (
    GraphContent,
    GraphEdge,
    GraphLayout,
    GraphNode,
    KGDraft,
    KGVersion,
)
from app.domain_model.kg_draft.value_objects import (
    NodeKind,
    NodePosition,
    RelationshipKind,
    VersionStatus,
    Viewport,
)
from app.persistence.models import (
    GraphEdgeRow,
    GraphNodeRow,
    KGDraftRow,
    KGVersionRow,
    VersionLayoutRow,
)


def layout_to_json(layout: GraphLayout) -> dict[str, Any]:
    return {
        "positions": {str(k): {"x": p.x, "y": p.y} for k, p in layout.positions.items()},
        "viewport": {"x": layout.viewport.x, "y": layout.viewport.y, "zoom": layout.viewport.zoom},
    }


def _layout(positions: dict[str, Any], viewport: dict[str, Any]) -> GraphLayout:
    return GraphLayout(
        positions={uuid.UUID(k): NodePosition(v["x"], v["y"]) for k, v in positions.items()},
        viewport=Viewport(viewport["x"], viewport["y"], viewport["zoom"]),
    )


def layout_from_json(data: dict[str, Any] | None) -> GraphLayout | None:
    if data is None:
        return None
    return _layout(data.get("positions", {}), data["viewport"])


def version_to_domain(
    row: KGVersionRow,
    nodes: Iterable[GraphNodeRow],
    edges: Iterable[GraphEdgeRow],
    layout: VersionLayoutRow | None,
    legacy_unsupported: bool = False,
) -> KGVersion:
    return KGVersion(
        id=row.id,
        draft_id=row.draft_id,
        curriculum_id=row.curriculum_id,
        number=row.number,
        status=VersionStatus(row.status),
        based_on_version_id=row.based_on_version_id,
        content=GraphContent(
            nodes=tuple(
                GraphNode(n.node_id, NodeKind(n.kind), n.properties, tuple(n.source_refs))
                for n in nodes
            ),
            edges=tuple(
                GraphEdge(
                    e.edge_id,
                    e.source_node_id,
                    e.target_node_id,
                    RelationshipKind(e.kind),
                    e.properties,
                    tuple(e.source_refs),
                )
                for e in edges
            ),
        ),
        layout=_layout(layout.positions, layout.viewport) if layout else GraphLayout(),
        created_by=row.created_by,
        schema_version=row.schema_version,
        edit_revision=row.edit_revision,
        created_at=row.created_at,
        legacy_unsupported=legacy_unsupported,
    )


def draft_to_domain(row: KGDraftRow, current: KGVersion | None) -> KGDraft:
    return KGDraft(
        id=row.id,
        curriculum_id=row.curriculum_id,
        created_by=row.created_by,
        title=row.title,
        schema_version=row.schema_version,
        edit_revision=row.edit_revision,
        layout=layout_from_json(row.layout),
        current_version_id=row.current_version_id,
        current_number=row.current_number,
        created_at=row.created_at,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
        deleted_at=row.deleted_at,
        deleted_by=row.deleted_by,
        legacy_migration=row.legacy_migration,
        current_version=current,
    )


def version_to_rows(
    version: KGVersion,
) -> tuple[KGVersionRow, list[dict], list[dict], VersionLayoutRow]:
    row = KGVersionRow(
        id=version.id,
        draft_id=version.draft_id,
        curriculum_id=version.curriculum_id,
        number=version.number,
        status=version.status.value,
        based_on_version_id=version.based_on_version_id,
        schema_version=version.schema_version,
        edit_revision=version.edit_revision,
        created_by=version.created_by,
    )
    nodes = [
        {
            "version_id": version.id,
            "node_id": n.id,
            "ordinal": i,
            "kind": n.kind.value,
            "properties": dict(n.properties),
            "source_refs": list(n.source_refs),
        }
        for i, n in enumerate(version.content.nodes)
    ]
    edges = [
        {
            "version_id": version.id,
            "edge_id": e.id,
            "ordinal": i,
            "source_node_id": e.source,
            "target_node_id": e.target,
            "kind": e.kind.value,
            "properties": dict(e.properties),
            "source_refs": list(e.source_refs),
        }
        for i, e in enumerate(version.content.edges)
    ]
    layout_json = layout_to_json(version.layout)
    layout = VersionLayoutRow(
        version_id=version.id,
        positions=layout_json["positions"],
        viewport=layout_json["viewport"],
    )
    return row, nodes, edges, layout
