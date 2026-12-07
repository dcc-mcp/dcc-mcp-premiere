"""Tests for bounded, native footage interpretation frame-rate reads.

The doubles mirror pinned adobepy 0.12.0 structured DOM access: the ``module``
root exposes static classes (``Project``, ``FolderItem``, ``ClipProjectItem``),
the active project comes from ``Project.getActiveProject()``, bins are reached
with ``FolderItem.cast()`` / ``getItems()``, and footage is cast with the
static ``ClipProjectItem.cast(projectItem)``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from adobe.core.dom import DomObject

from dcc_mcp_premiere import operations
from dcc_mcp_premiere.operations import PremiereOperationError


class FakeNode(DomObject):
    """A DOM reference whose properties and methods are supplied explicitly."""

    def __init__(self, dom, name, *, type_name="FakeDom"):
        super().__init__(dom.namespace, name, type_name)
        self.dom = dom
        self.properties = {}
        self.methods = {}
        self.calls = []

    def get(self, member, *, timeout_ms=None):
        self.calls.append(("get", member))
        return self.dom.decode(self.properties.get(member))

    def call(self, member, *args, **kwargs):
        self.calls.append(("call", member, args))
        handler = self.methods[member]
        return self.dom.decode(handler(*args) if callable(handler) else handler)


class FakeNamespace:
    def __init__(self, dom):
        self.dom = dom

    def release(self, receiver, *, timeout_ms=None):
        return self.dom.release(receiver)


class FakeDom:
    def __init__(self, *, project_guid="guid-1", release_error=False):
        self.release_error = release_error
        self.released = []
        self.namespace = FakeNamespace(self)
        self.node_by_key = {}
        self.root_item = self.node("root", "ROOT")
        self.root_item.methods["getId"] = lambda: "root"

        self.project = self.node("project")
        self.project.properties["guid"] = project_guid
        self.project.methods["getRootItem"] = self.root_item
        self.project_class = self.node("project-class")
        self.project_class.methods["getActiveProject"] = self.project
        self.folder_class = self.node("folder-class")
        self.clip_class = self.node("clip-class")
        self.module = self.node("module-node")
        for name, value in (
            ("Project", self.project_class),
            ("FolderItem", self.folder_class),
            ("ClipProjectItem", self.clip_class),
        ):
            self.module.properties[name] = value
        self.folder_class.methods["cast"] = self._folder_cast
        self.clip_class.methods["cast"] = self._clip_cast

    def node(self, name, item_type=None):
        node = FakeNode(self, name)
        if item_type is not None:
            node.properties["type"] = item_type
        return node

    def item(
        self, name, item_id, *, item_type="CLIP", rate=None, rate_error=None, id_sequence=None
    ):
        ids = list(id_sequence) if id_sequence is not None else [item_id]

        def get_id():
            return ids.pop(0) if len(ids) > 1 else ids[0]

        item = self.node(f"item-{name}", item_type)
        item.methods["getId"] = get_id
        self.node_by_key[item.reference] = item
        if item_type == "CLIP":
            interp = self.node(f"interp-{name}")
            if rate_error is not None:

                def failing_rate():
                    raise rate_error

                interp.methods["getFrameRate"] = failing_rate
            else:
                interp.methods["getFrameRate"] = rate
            clip = self.node(f"clip-{name}")
            clip.methods["getFootageInterpretation"] = interp
            self.clip_payload = getattr(self, "clip_payload", {})
            self.clip_payload[item] = clip
        return item

    def add_to_root(self, items):
        self.root_item.methods["getItems"] = lambda: list(items)

    def _folder_cast(self, project_item):
        if project_item is self.root_item or project_item.properties.get("type") in ("BIN", "ROOT"):
            folder = self.node(f"folder-of-{project_item.reference}", "BIN")
            folder.methods["getItems"] = lambda: (
                list(self.root_item.methods.get("getItems", lambda: [])())
                if project_item is self.root_item
                else []
            )
            return folder
        return None

    def _clip_cast(self, project_item):
        if getattr(self, "clip_cast_error", None) is not None:
            raise self.clip_cast_error
        return getattr(self, "clip_payload", {}).get(project_item)

    def root(self, name):
        assert name == "module"
        return self.module

    def decode(self, value):
        if isinstance(value, (list, tuple)):
            return [self.decode(item) for item in value]
        return value

    def release(self, reference):
        self.released.append(reference.reference)
        if self.release_error:
            raise RuntimeError("release failed")


class FakeApp:
    def __init__(self, dom, *, capability_error=None):
        self.project = SimpleNamespace(guid=dom.project.properties["guid"])
        self.dom = dom
        self.capability_error = capability_error
        self.required = []

    def require_method(self, _namespace, _method):
        if self.capability_error is not None:
            raise self.capability_error


def make_app(dom, *, capability_error=None):
    app = FakeApp(dom, capability_error=capability_error)
    return app, lambda: app


def test_reads_exact_fractional_footage_interpretation_rate():
    dom = FakeDom()
    item_a = dom.item("a", "item-1", rate=23.976023976023978)
    item_b = dom.item("b", "item-2", rate=24.0)
    dom.add_to_root([item_a, item_b])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-2", app_factory=factory)

    assert result["status"] == "available"
    assert result["frame_rate"] == 24.0
    assert result["reason"] is None
    assert result["project_item_id"] == "item-2"
    assert result["project_guid"] == "guid-1"
    assert "interpretation" in result["source"]
    assert ("call", "getActiveProject", ()) in dom.project_class.calls
    assert ("call", "getRootItem", ()) in dom.project.calls
    assert any(call[1] == "cast" and call[2] == (dom.root_item,) for call in dom.folder_class.calls)
    assert any(call[1] == "cast" and call[2] == (item_b,) for call in dom.clip_class.calls)
    assert ("call", "getFootageInterpretation", ()) in dom.clip_payload[item_b].calls


def test_preserves_fractional_value_without_rounding():
    dom = FakeDom()
    item = dom.item("c", 7, rate=23.976023976023978)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id=7, app_factory=factory)

    assert result["frame_rate"] == 23.976023976023978
    assert result["frame_rate"] != 24
    assert result["project_item_id"] == "7"


def test_bins_and_sequences_are_not_applicable():
    for item_type in ("BIN", "ROOT", "SEQUENCE"):
        dom = FakeDom()
        item = dom.item("bin", "bin-1", item_type=item_type)
        dom.add_to_root([item])
        _app, factory = make_app(dom)
        result = operations.get_media_frame_rate(project_item_id="bin-1", app_factory=factory)
        assert result["status"] == "not_applicable"
        assert result["reason"] == "project_item_is_not_media"
        assert result["frame_rate"] is None


def test_invalid_and_non_numeric_rates_are_unavailable():
    for rate in (-1, 0, float("nan"), float("inf"), "24", None, True):
        dom = FakeDom()
        item = dom.item("x", "item-1", rate=rate)
        dom.add_to_root([item])
        _app, factory = make_app(dom)
        result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
        assert result["status"] == "unavailable"
        assert result["reason"] == "invalid_frame_rate"
        assert result["frame_rate"] is None


def test_missing_id_and_bad_arguments_are_never_reported_as_success():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    missing = operations.get_media_frame_rate(project_item_id="missing", app_factory=factory)
    assert missing["status"] == "unavailable"
    assert missing["reason"] == "project_item_not_found"

    with pytest.raises(PremiereOperationError, match="project_item_id"):
        operations.get_media_frame_rate(project_item_id="", app_factory=factory)
    with pytest.raises(PremiereOperationError, match="scan_limit"):
        operations.get_media_frame_rate(project_item_id="item-1", scan_limit=0, app_factory=factory)


def test_scan_limit_and_time_budget_prevent_false_success():
    dom = FakeDom()
    items = [dom.item(str(i), f"item-{i}", rate=24) for i in range(4)]
    dom.add_to_root(items)
    _app, factory = make_app(dom)

    limited = operations.get_media_frame_rate(
        project_item_id="item-3", scan_limit=2, app_factory=factory
    )
    assert limited["status"] == "unavailable"
    assert limited["reason"] == "scan_limit_exceeded"
    assert limited["scan_truncated"] is True

    ticks = iter([0.0, 1.0, 11.0, 12.0, 13.0, 14.0])
    timed = operations.get_media_frame_rate(
        project_item_id="item-3", app_factory=factory, _clock=lambda: next(ticks)
    )
    assert timed["status"] == "unavailable"
    assert timed["reason"] == "time_budget_exceeded"


def test_item_change_during_read_rejects_success():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24, id_sequence=["item-1", "other-item"])
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    changed = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert changed["status"] == "unavailable"
    assert changed["reason"] == "project_item_changed_during_read"


def test_missing_dom_capability_and_api_failures_are_explicit():
    from adobe.core.errors import CapabilityError as DomCapabilityError

    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    _app, factory = make_app(dom, capability_error=DomCapabilityError("no dom"))
    blocked = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert blocked["status"] == "unavailable"
    assert "dom_capability_unavailable" in blocked["reason"]

    no_dom_app, no_dom_factory = make_app(FakeDom())
    no_dom_app.dom = None
    no_dom = operations.get_media_frame_rate(project_item_id="item-1", app_factory=no_dom_factory)
    assert no_dom["status"] == "unavailable"
    assert no_dom["reason"] == "dom_namespace_unavailable"

    cast_dom = FakeDom()
    cast_item = cast_dom.item("x", "item-1", rate=24)
    cast_dom.add_to_root([cast_item])
    cast_dom.clip_cast_error = TypeError("clip cast failed")
    _app, cast_factory = make_app(cast_dom)
    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=cast_factory)
    assert result["status"] == "unavailable"
    assert "unsupported_host_api" in result["reason"]


def test_dom_references_are_always_released_even_on_failure():
    dom = FakeDom(release_error=True)
    item = dom.item("x", "item-1", rate=None)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)

    assert item.reference in dom.released
    assert dom.root_item.reference in dom.released
    assert len(dom.released) == len(set(dom.released))
