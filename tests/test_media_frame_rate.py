"""Tests for bounded, native footage interpretation frame-rate reads."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from adobe.core.dom import DomObject

from dcc_mcp_premiere import operations
from dcc_mcp_premiere.operations import PremiereOperationError


class Ref(DomObject):
    """A DomObject whose RPC replies are supplied by an in-memory node map."""

    def __init__(self, host, reference, node):
        super().__init__(host.namespace, reference, node.get("type_name", "FakeDom"))
        self._host = host
        self._node = node
        self.calls = []

    def get(self, member, *, timeout_ms=None):
        self.calls.append(("get", member))
        return self._host.decode(self._node.get("members", {}).get(member))

    def call(self, member, *args, **kwargs):
        self.calls.append(("call", member, args))
        handler = self._node.get("methods", {}).get(member)
        return self._host.decode(handler(*args) if callable(handler) else handler)


class FakeNamespace:
    def __init__(self, host):
        self._host = host

    def release(self, receiver, *, timeout_ms=None):
        return self._host.release(receiver)


class FakeHost:
    def __init__(self):
        self.nodes = {}
        self.released = []
        self.release_error = False
        self.namespace = FakeNamespace(self)

    def add(self, reference, **node):
        self.nodes.setdefault(reference, node)
        return Ref(self, reference, self.nodes[reference])

    def decode(self, value):
        if isinstance(value, Ref):
            return value
        if isinstance(value, (list, tuple)):
            return [self.decode(item) for item in value]
        return value

    def release(self, reference):
        self.released.append(reference.reference)
        if self.release_error:
            raise RuntimeError("release failed")


class FakePremiereDom:
    """Presents an app -> project -> rootItem chain over the in-memory node map."""

    def __init__(self, host, root_item, *, release_error=False):
        self.host = host
        self.release_error = release_error
        self.project = host.add("project-node", members={"rootItem": root_item})
        self.app = host.add("app-node", members={"project": self.project})

    def root(self, name):
        assert name == "app"
        return self.app

    def release(self, reference):
        self.host.release(reference)
        if self.release_error:
            raise RuntimeError("release failed")


class FakeApp:
    def __init__(self, project, dom, *, capability_error=None):
        self.project = project
        self.dom = dom
        self.capability_error = capability_error
        self.required = []

    def require_method(self, _namespace, _method):
        if self.capability_error is not None:
            raise self.capability_error


def make_item(
    host,
    item_id,
    *,
    is_bin=False,
    is_sequence=False,
    children=None,
    cast=None,
    cast_error=None,
    id_sequence=None,
):
    ids = list(id_sequence) if id_sequence is not None else [item_id]

    def get_id():
        return ids.pop(0) if len(ids) > 1 else ids[0]

    methods = {"getId": get_id, "isBin": is_bin, "isSequence": is_sequence}
    if cast_error is not None:

        def failing_cast(*_args):
            raise cast_error

        methods["cast"] = failing_cast
    else:
        methods["cast"] = cast

    return host.add(
        f"ref-{item_id}",
        methods=methods,
        members={"children": children} if children is not None else {},
    )


def make_media(host, item_id, frame_rate, *, id_sequence=None, rate_error=None):
    interp_methods = {}
    if rate_error is not None:

        def failing_rate():
            raise rate_error

        interp_methods["getFrameRate"] = failing_rate
    else:
        interp_methods["getFrameRate"] = frame_rate
    interpretation = host.add(f"interp-{item_id}", methods=interp_methods)
    clip = host.add(
        f"clip-{item_id}",
        methods={"getFootageInterpretation": interpretation},
    )
    return make_item(host, item_id, cast=clip, id_sequence=id_sequence)


def build(
    host, root_children, *, project_guid="guid-1", release_error=False, capability_error=None
):
    root = make_item(host, "root", is_bin=True, children=root_children)
    dom = FakePremiereDom(host, root, release_error=release_error)
    app = FakeApp(SimpleNamespace(guid=project_guid), dom, capability_error=capability_error)
    return root, app, lambda: app


def test_reads_exact_fractional_footage_interpretation_rate():
    host = FakeHost()
    item_b = make_media(host, "item-2", 24.0)
    item_a = make_media(host, "item-1", 23.976023976023978)
    root, app, factory = build(host, [item_a, item_b])

    result = operations.get_media_frame_rate(project_item_id="item-2", app_factory=factory)

    assert result["status"] == "available"
    assert result["frame_rate"] == 24.0
    assert result["reason"] is None
    assert result["project_item_id"] == "item-2"
    assert result["project_guid"] == "guid-1"
    assert "interpretation" in result["source"]
    assert ("call", "cast", ("ClipProjectItem",)) in item_b.calls


def test_preserves_fractional_value_without_rounding():
    host = FakeHost()
    item = make_media(host, 7, 23.976023976023978)
    _root, _app, factory = build(host, [item])

    result = operations.get_media_frame_rate(project_item_id=7, app_factory=factory)

    assert result["frame_rate"] == 23.976023976023978
    assert result["frame_rate"] != 24
    assert result["project_item_id"] == "7"


def test_bins_and_sequences_are_not_applicable():
    for flags in ({"is_bin": True}, {"is_sequence": True}):
        host = FakeHost()
        item = make_item(host, "bin-1", **flags)
        _root, _app, factory = build(host, [item])
        result = operations.get_media_frame_rate(project_item_id="bin-1", app_factory=factory)
        assert result["status"] == "not_applicable"
        assert result["reason"] == "project_item_is_not_media"
        assert result["frame_rate"] is None
        assert ("call", "cast", ("ClipProjectItem",)) not in item.calls


def test_invalid_and_non_numeric_rates_are_unavailable():
    for rate in (-1, 0, float("nan"), float("inf"), "24", None, True):
        host = FakeHost()
        item = make_media(host, "item-1", rate)
        _root, _app, factory = build(host, [item])
        result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
        assert result["status"] == "unavailable"
        assert result["reason"] == "invalid_frame_rate"
        assert result["frame_rate"] is None


def test_missing_id_and_bad_arguments_are_never_reported_as_success():
    host = FakeHost()
    item = make_media(host, "item-1", 24)
    _root, _app, factory = build(host, [item])

    missing = operations.get_media_frame_rate(project_item_id="missing", app_factory=factory)
    assert missing["status"] == "unavailable"
    assert missing["reason"] == "project_item_not_found"

    with pytest.raises(PremiereOperationError, match="project_item_id"):
        operations.get_media_frame_rate(project_item_id="", app_factory=factory)
    with pytest.raises(PremiereOperationError, match="scan_limit"):
        operations.get_media_frame_rate(project_item_id="item-1", scan_limit=0, app_factory=factory)


def test_scan_limit_and_time_budget_prevent_false_success():
    host = FakeHost()
    items = [make_media(host, f"item-{index}", 24) for index in range(4)]
    _root, _app, factory = build(host, items)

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
    host = FakeHost()
    item = make_media(host, "item-1", 24, id_sequence=["item-1", "other-item"])
    _root, _app, factory = build(host, [item])
    changed = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert changed["status"] == "unavailable"
    assert changed["reason"] == "project_item_changed_during_read"


def test_missing_dom_capability_and_api_failures_are_explicit():
    from adobe.core.errors import CapabilityError as DomCapabilityError

    host = FakeHost()
    item = make_item(host, "item-1")
    _root, _app, factory = build(host, [item], capability_error=DomCapabilityError("no dom"))
    blocked = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert blocked["status"] == "unavailable"
    assert "dom_capability_unavailable" in blocked["reason"]

    _root, no_dom_app, no_dom_factory = build(host, [item])
    no_dom_app.dom = None
    no_dom = operations.get_media_frame_rate(project_item_id="item-1", app_factory=no_dom_factory)
    assert no_dom["status"] == "unavailable"
    assert no_dom["reason"] == "dom_namespace_unavailable"

    for error in (AttributeError("no cast"), TypeError("bad cast")):
        failing_host = FakeHost()
        failing_item = make_item(failing_host, "item-1", cast_error=error)
        _root, _app, failing_factory = build(failing_host, [failing_item])
        result = operations.get_media_frame_rate(
            project_item_id="item-1", app_factory=failing_factory
        )
        assert result["status"] == "unavailable"
        assert "unsupported_host_api" in result["reason"]


def test_dom_references_are_always_released_even_on_failure():
    host = FakeHost()
    item = make_media(host, "item-1", None)
    root, _app, factory = build(host, [item], release_error=True)

    operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)

    assert root.reference in host.released
    assert item.reference in host.released
    assert len(host.released) == len(set(host.released))
