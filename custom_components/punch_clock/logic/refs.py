"""Find and rewrite entity references in a configuration."""

from dataclasses import replace
from typing import Any

from .model import Action, Block, Condition, Config, EntityAction, Group, ServiceAction, Tab


def entity_references(config: Config) -> set[str]:
    """Every entity ID used anywhere: conditions, actions, defaults and service targets."""
    found: set[str] = set()
    for tab in config.tabs:
        tab_references(tab, found)
    for block in config.blocks:
        block_references(block, found)
    return found


def tab_references(tab: Tab, found: set[str]) -> None:
    """Add the entity IDs a tab uses (conditions and defaults) to ``found``."""
    _group_refs(tab.conditions, found)
    found.update(a.entity_id for a in tab.defaults)


def block_references(block: Block, found: set[str]) -> None:
    """Add the entity IDs a block uses (conditions, actions, service targets) to ``found``."""
    _group_refs(block.conditions, found)
    for action in block.actions:
        if isinstance(action, EntityAction):
            found.add(action.entity_id)
        else:
            found.update(action.target.get("entity_id", []))


def _group_refs(group: Group, found: set[str]) -> None:
    for item in group.items:
        if isinstance(item, Group):
            _group_refs(item, found)
        else:
            found.add(item.entity_id)


def rename_entity(config: Config, old: str, new: str) -> Config:
    """Return a copy of the config with every reference to ``old`` replaced by ``new``."""
    if old not in entity_references(config):
        return config
    return replace(
        config,
        tabs=tuple(rename_in_tab(t, old, new) for t in config.tabs),
        blocks=tuple(rename_in_block(b, old, new) for b in config.blocks),
    )


def rename_in_tab(tab: Tab, old: str, new: str) -> Tab:
    return replace(
        tab,
        conditions=_rename_in_group(tab.conditions, old, new),
        defaults=tuple(_rename_in_entity_action(a, old, new) for a in tab.defaults),
    )


def rename_in_block(block: Block, old: str, new: str) -> Block:
    return replace(
        block,
        conditions=_rename_in_group(block.conditions, old, new),
        actions=tuple(_rename_in_action(a, old, new) for a in block.actions),
    )


def _rename_in_group(group: Group, old: str, new: str) -> Group:
    items: list[Condition | Group] = []
    for item in group.items:
        if isinstance(item, Group):
            items.append(_rename_in_group(item, old, new))
        elif item.entity_id == old:
            items.append(replace(item, entity_id=new))
        else:
            items.append(item)
    return replace(group, items=tuple(items))


def _rename_in_entity_action(a: EntityAction, old: str, new: str) -> EntityAction:
    return replace(a, entity_id=new) if a.entity_id == old else a


def _rename_in_action(a: Action, old: str, new: str) -> Action:
    if isinstance(a, EntityAction):
        return _rename_in_entity_action(a, old, new)
    return _rename_in_service_action(a, old, new)


def _rename_in_service_action(a: ServiceAction, old: str, new: str) -> ServiceAction:
    ids = a.target.get("entity_id")
    if not ids or old not in ids:
        return a
    target: dict[str, Any] = dict(a.target)
    target["entity_id"] = [new if e == old else e for e in ids]
    return replace(a, target=target)
