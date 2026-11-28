"""Plugin system (IF-SYS-008; EX-01..EX-04).

Hosts extend InsightFlow in-process, through one registry, with four kinds of extension:

* **tools and templates** for the bounded agent (EX-01): :class:`ToolSpec`,
  :class:`TemplateSpec`;
* **document loaders** with an ACL mapper (EX-02): :class:`CollectionLoader`;
* **chart types** (EX-03): :class:`ChartSpec`, checked for accessibility at run time;
* **normalizer dictionaries** (EX-04) are plain YAML (``normalizer.pack_dictionaries`` /
  ``tenant_dictionaries``), validated by :func:`insightflow.normalize.load_lexicon`. They
  need no code, so they are not registered here.

Plugins are registered programmatically (``client.plugins.add_tool(...)``) or by listing
modules in ``plugins.modules``. Each module must define ``register(registry)``; modules are
imported at ``open()`` and on ``reload()``. Import or registration failures stop the client
from opening (``IF-PLUGIN-LOAD``): a half-loaded extension set is never served.

Guarantees, whatever a plugin does:

* plugins never receive a connector, the metadata store or the policy engine;
* every data access goes through the policy-scoped executor;
* every tool call is re-authorized for the original principal;
* under ``profile: zero_cost`` only ``read_only`` tools are accepted; ``writes`` and
  ``external_network`` tools additionally need ``profile: extended`` and an explicit
  ``plugins.allow_side_effects`` entry;
* the registry is listed in the zero-cost attestation (``doctor --zero-cost``) and in
  ``client.plugins.describe()``.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from insightflow.agent.extensions import (
    AgentExtensions,
    PluginError,
    SideEffect,
    TemplateSpec,
    ToolCall,
    ToolSpec,
)
from insightflow.charts.extensions import ChartSpec, accessibility_problems, base_spec
from insightflow.rag.extensions import CollectionLoader, LoadedDocument

__all__ = [
    "ChartSpec",
    "CollectionLoader",
    "LoadedDocument",
    "PluginError",
    "PluginRegistry",
    "TemplateSpec",
    "ToolCall",
    "ToolSpec",
    "accessibility_problems",
    "base_spec",
]


@dataclass(slots=True)
class PluginRegistry:
    profile: str = "zero_cost"
    allow_side_effects: frozenset[str] = frozenset()
    agent: AgentExtensions = field(default_factory=AgentExtensions)
    loaders: list[CollectionLoader] = field(default_factory=list)
    charts: list[ChartSpec] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    #: Called after every change so the open client picks it up (set by the client).
    on_change: Any = None

    # -- registration -----------------------------------------------------------------

    def add_tool(self, spec: ToolSpec) -> None:
        spec.validate()
        self._check_side_effect(spec.name, spec.side_effect)
        if spec.name in self.agent.tools:
            raise PluginError(f"tool {spec.name!r} is already registered")
        self.agent.tools[spec.name] = spec
        self._changed()

    def add_template(self, spec: TemplateSpec) -> None:
        spec.validate()
        if spec.name in self.agent.templates:
            raise PluginError(f"template {spec.name!r} is already registered")
        self.agent.templates[spec.name] = spec
        self._changed()

    def add_loader(self, loader: CollectionLoader) -> None:
        loader.validate()
        taken = {s for ld in self.loaders for s in ld.suffixes}
        if taken & set(loader.suffixes) or any(ld.name == loader.name for ld in self.loaders):
            raise PluginError(
                f"loader {loader.name!r} or one of its suffixes is already registered"
            )
        self.loaders.append(loader)
        self._changed()

    def add_chart(self, spec: ChartSpec) -> None:
        spec.validate()
        if any(c.name == spec.name for c in self.charts):
            raise PluginError(f"chart {spec.name!r} is already registered")
        self.charts.append(spec)
        self._changed()

    def load_modules(self, modules: Iterable[str]) -> None:
        for name in modules:
            try:
                mod = importlib.import_module(name)
                register = mod.register
            except (ImportError, AttributeError) as exc:
                raise PluginError(
                    f"plugin module {name!r} cannot be loaded ({type(exc).__name__}); it must be "
                    "importable and define register(registry)",
                    code="IF-PLUGIN-LOAD",
                ) from None
            try:
                register(self)
            except PluginError:
                raise
            except Exception as exc:
                raise PluginError(
                    f"plugin module {name!r} failed to register ({type(exc).__name__})",
                    code="IF-PLUGIN-LOAD",
                ) from None
            self.modules.append(name)

    # -- reporting --------------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        return {
            "modules": list(self.modules),
            "tools": [
                {
                    "name": t.name,
                    "side_effect": t.side_effect,
                    "required_roles": list(t.required_roles),
                    "required_metrics": list(t.required_metrics),
                    "description": t.description,
                }
                for t in self.agent.tools.values()
            ],
            "templates": [
                {"name": t.name, "description": t.description}
                for t in self.agent.templates.values()
            ],
            "loaders": [
                {"name": ld.name, "suffixes": list(ld.suffixes), "collection": ld.collection}
                for ld in self.loaders
            ],
            "charts": [c.name for c in self.charts],
        }

    # -- internals --------------------------------------------------------------------

    def _check_side_effect(self, name: str, effect: SideEffect) -> None:
        if effect == "read_only":
            return
        if self.profile != "extended":
            raise PluginError(
                f"tool {name!r} declares side effect {effect!r}; the zero-cost profile accepts "
                "read_only tools only",
                code="IF-PLUGIN-SIDE-EFFECT",
            )
        if effect not in self.allow_side_effects:
            raise PluginError(
                f"tool {name!r} declares side effect {effect!r}, which plugins.allow_side_effects "
                "does not list",
                code="IF-PLUGIN-SIDE-EFFECT",
            )

    def _changed(self) -> None:
        if callable(self.on_change):
            self.on_change()
