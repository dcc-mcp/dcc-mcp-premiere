"""Tests for bounded, native footage interpretation frame-rate reads.

The doubles mirror pinned adobepy 0.12.0 structured DOM access: the ``module``
root exposes static classes (``Project``, ``FolderItem``, ``ClipProjectItem``),
the active project comes from ``Project.getActiveProject()``, bins are reached
with ``FolderItem.cast()`` / ``getItems()``, and footage is cast with the static
``ClipProjectItem.cast(projectItem)``. Both the string type names from newer
hosts and the numeric ``ProjectItem.type`` reported by Premiere 25.6 are
covered.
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


class FakeGuid(DomObject):
    """A native Guid exposed as a DOM reference with a toString() method."""

    def __init__(self, dom, reference, value):
        super().__init__(dom.namespace, reference, "Guid")
        self.dom = dom
        self.value = value
        self.methods = {"toString": lambda: value}

    def get(self, member, *, timeout_ms=None):
        return self.dom.decode(self.methods.get(member))

    def call(self, member, *args, **kwargs):
        handler = self.methods[member]
        return self.dom.decode(handler(*args) if callable(handler) else handler)


class FakeDom:
    """DOM fixture; ``folder_types`` may use string or numeric host values."""

    def __init__(
        self,
        *,
        project_guid="guid-1",
        release_error=False,
        folder_types=None,
        guid_as_dom_object=False,
    ):
        self.release_error = release_error
        self.released = []
        self.namespace = FakeNamespace(self)
        self.node_by_key = {}
        self.folder_types = set(folder_types) if folder_types is not None else {"BIN", "ROOT"}
        self.bin_items = {}
        self.folder_nodes = {}
        self.guid_as_dom_object = guid_as_dom_object
        self.root_item = self.node("root", next(iter(self.folder_types)))
        self.root_item.methods["getId"] = lambda: "root"

        self.project = self.node("project")
        self.project.properties["guid"] = (
            FakeGuid(self, "guid-ref-1", project_guid) if guid_as_dom_object else project_guid
        )
        self.project.methods["getRootItem"] = self.root_item
        self.project_class = self.node("project-class")
        self.project_class.methods["getActiveProject"] = self.active_project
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
        self.active_project_result = self.project

    def active_project(self):
        return self.active_project_result

    def node(self, name, item_type=None):
        node = FakeNode(self, name)
        if item_type is not None:
            node.properties["type"] = item_type
        return node

    def item(
        self,
        name,
        item_id,
        *,
        item_type="CLIP",
        rate=None,
        rate_error=None,
        id_sequence=None,
        is_clip=None,
        is_sequence=False,
    ):
        ids = list(id_sequence) if id_sequence is not None else [item_id]

        def get_id():
            return ids.pop(0) if len(ids) > 1 else ids[0]

        item = self.node(f"item-{name}", item_type)
        item.methods["getId"] = get_id
        self.node_by_key[item.reference] = item
        clip_wanted = item_type == "CLIP" if is_clip is None else is_clip
        if clip_wanted:
            interp = self.node(f"interp-{name}")
            if rate_error is not None:

                def failing_rate():
                    raise rate_error

                interp.methods["getFrameRate"] = failing_rate
            else:
                interp.methods["getFrameRate"] = rate
            clip = self.node(f"clip-{name}")
            clip.methods["getFootageInterpretation"] = interp
            clip.methods["isSequence"] = is_sequence
            self.clip_payload = getattr(self, "clip_payload", {})
            self.clip_payload[item] = clip
        return item

    def bin(self, name, bin_id, *, item_type="BIN"):
        item = self.node(f"bin-{name}", item_type)
        item.methods["getId"] = lambda: bin_id
        self.node_by_key[item.reference] = item
        return item

    def add_to_root(self, items):
        self.root_item.methods["getItems"] = lambda: list(items)

    def add_to_bin(self, bin_item, items):
        self.bin_items[bin_item.reference] = list(items)

    def _folder_cast(self, project_item):
        item_type = project_item.properties.get("type")
        if project_item is not self.root_item and item_type not in self.folder_types:
            return None
        key = project_item.reference
        if key not in self.folder_nodes:
            folder = self.node(f"folder-of-{key}", next(iter(self.folder_types)))
            if project_item is self.root_item:
                folder.methods["getItems"] = lambda: list(
                    self.root_item.methods.get("getItems", lambda: [])()
                )
            else:
                folder.methods["getItems"] = lambda: list(self.bin_items.get(key, []))
            self.folder_nodes[key] = folder
        return self.folder_nodes[key]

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


class SwitchingApp:
    """Facade exposes different projects across the two read phases."""

    def __init__(self, dom, guids):
        self.dom = dom
        self.guids = list(guids)
        self.reads = 0

    @property
    def project(self):
        index = min(self.reads, len(self.guids) - 1)
        self.reads += 1
        return SimpleNamespace(guid=self.guids[index])

    def require_method(self, _namespace, _method):
        return None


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
    assert missing["scan_truncated"] is False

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


def test_exact_scan_limit_complete_tree_is_not_reported_as_overflow():
    dom = FakeDom()
    # Two children, both scanned with scan_limit=2: scanned == scan_limit but
    # the queue is empty, so this is a complete search, not an overflow.
    items = [dom.item(str(i), f"item-{i}", rate=24) for i in range(2)]
    dom.add_to_root(items)
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(
        project_item_id="absent", scan_limit=2, app_factory=factory
    )
    assert result["reason"] == "project_item_not_found"
    assert result["scanned"] == 2
    assert result["scan_truncated"] is False


def test_depth_limit_is_reported_instead_of_not_found():
    dom = FakeDom()
    # 35 nested bins: children of the bin at depth 32 cannot be traversed.
    bins = [dom.bin(str(i), f"bin-{i}") for i in range(35)]
    dom.add_to_root([bins[0]])
    for parent, child in zip(bins, bins[1:]):
        dom.add_to_bin(parent, [child])
    hidden = dom.item("hidden", "target", rate=24)
    dom.add_to_bin(bins[-1], [hidden])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="target", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"] == "depth_limit_exceeded"
    assert result["scan_truncated"] is True


def test_unvisited_children_are_released_on_early_match():
    dom = FakeDom()
    matched = dom.item("a", "item-a", rate=24)
    unvisited = dom.item("b", "item-b", rate=24)
    dom.add_to_root([matched, unvisited])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-a", app_factory=factory)
    assert result["status"] == "available"
    assert unvisited.reference in dom.released
    assert len(dom.released) == len(set(dom.released))


def test_numeric_item_types_from_premiere_25_6_traverse_and_classify():
    # Premiere 25.6 reports ProjectItem.type as a number; the named
    # ProjectItemType constants only exist from 27.0.
    dom = FakeDom(folder_types={0, 1})
    bin_item = dom.bin("numeric-bin", "bin-1", item_type=1)
    media = dom.item("media", "media-1", item_type=2, rate=23.976023976023978, is_clip=True)
    nested_bin = dom.bin("nested", "bin-2", item_type=1)
    sequence = dom.item("seq", "seq-1", item_type=2, is_clip=True, is_sequence=True, rate=29.97)
    dom.add_to_root([bin_item, sequence])
    dom.add_to_bin(bin_item, [nested_bin, media])
    _app, factory = make_app(dom)

    found = operations.get_media_frame_rate(project_item_id="media-1", app_factory=factory)
    assert found["status"] == "available"
    assert found["frame_rate"] == 23.976023976023978

    bin_result = operations.get_media_frame_rate(project_item_id="bin-1", app_factory=factory)
    assert bin_result["status"] == "not_applicable"
    assert bin_result["reason"] == "project_item_is_not_media"

    seq_result = operations.get_media_frame_rate(project_item_id="seq-1", app_factory=factory)
    assert seq_result["status"] == "not_applicable"
    assert seq_result["reason"] == "project_item_is_not_media"
    assert ("call", "getFootageInterpretation", ()) not in dom.clip_payload[sequence].calls


def test_sequence_clip_is_rejected_before_footage_read():
    dom = FakeDom()
    sequence = dom.item("seq", "seq-1", rate=29.97, is_sequence=True)
    dom.add_to_root([sequence])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="seq-1", app_factory=factory)
    assert result["status"] == "not_applicable"
    assert result["reason"] == "project_item_is_not_media"
    assert ("call", "getFootageInterpretation", ()) not in dom.clip_payload[sequence].calls


def test_item_change_during_read_rejects_success():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24, id_sequence=["item-1", "other-item"])
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    changed = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert changed["status"] == "unavailable"
    assert changed["reason"] == "project_item_changed_during_read"


def test_absent_clip_api_reports_unavailable_not_not_applicable():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    del dom.module.properties["ClipProjectItem"]
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"] == "dom_clip_api_unavailable"


def test_project_switch_during_read_rejects_success():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])

    switched = dom.node("project-switched")
    switched.properties["guid"] = "guid-2"
    switched.methods["getRootItem"] = dom.root_item
    calls = {"count": 0}

    def reacquired():
        calls["count"] += 1
        return dom.project if calls["count"] == 1 else switched

    dom.project_class.methods["getActiveProject"] = reacquired
    app = SwitchingApp(dom, ["guid-1", "guid-2"])

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=lambda: app)
    assert result["status"] == "unavailable"
    assert result["reason"] == "project_changed_during_read"
    assert result["frame_rate"] is None


def test_initial_facade_and_dom_project_mismatch_rejects_success():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    app, factory = make_app(dom)
    app.project = SimpleNamespace(guid="guid-2")

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"] == "project_changed_during_read"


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


def test_sdk_timeout_from_frame_rate_is_tagged_unavailable_not_generic_error():
    from adobe.core.errors import TimeoutError as DomTimeoutError

    dom = FakeDom()
    item = dom.item("x", "item-1", rate=None, rate_error=DomTimeoutError("getFrameRate timed out"))
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    # The SDK error must be caught inside the operation and returned as a
    # tagged result; skill_support.invoke must not see a generic exception.
    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("sdk_error:")
    assert "getFrameRate timed out" in result["reason"]
    assert result["frame_rate"] is None

    # The tool entry point also surfaces a structured success payload, not the
    # generic exception response that skill_support uses for escaped errors.
    from dcc_mcp_premiere.skill_support import invoke

    payload = invoke(
        "getFrameRate SDK failure",
        operations.get_media_frame_rate,
        project_item_id="item-1",
        app_factory=factory,
    )
    assert payload["success"] is True
    assert payload["context"]["status"] == "unavailable"
    assert payload["context"]["reason"].startswith("sdk_error:")


def test_is_sequence_timeout_is_sdk_error_not_unsupported_host_api():
    from adobe.core.errors import TimeoutError as DomTimeoutError

    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    clip = dom.clip_payload[item]

    def failing_is_sequence():
        raise DomTimeoutError("isSequence timed out")

    clip.methods["isSequence"] = failing_is_sequence
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("sdk_error:")
    assert "isSequence timed out" in result["reason"]
    assert "unsupported_host_api" not in result["reason"]
    assert result["frame_rate"] is None


def test_is_sequence_api_support_failure_is_still_unsupported_host_api():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    clip = dom.clip_payload[item]

    def unsupported_is_sequence():
        raise TypeError("isSequence is not a function")

    clip.methods["isSequence"] = unsupported_is_sequence
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert "unsupported_host_api" in result["reason"]
    assert "isSequence is not a function" in result["reason"]
    assert result["frame_rate"] is None


def test_dom_references_are_always_released_even_on_failure():
    dom = FakeDom(release_error=True)
    item = dom.item("x", "item-1", rate=None)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)

    assert item.reference in dom.released
    assert dom.root_item.reference in dom.released
    assert len(dom.released) == len(set(dom.released))


# --- Regressions for review findings on head 3d95fab -------------------------


def test_dom_guid_reference_is_compared_canonically():
    dom = FakeDom(project_guid="guid-1", guid_as_dom_object=True)
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "available"
    assert result["project_guid"] == "guid-1"

    # A genuine switch to another canonical GUID is still rejected.
    dom2 = FakeDom(project_guid="guid-1", guid_as_dom_object=True)
    item2 = dom2.item("x", "item-1", rate=24)
    dom2.add_to_root([item2])
    switched = dom2.node("project-switched")
    switched.properties["guid"] = FakeGuid(dom2, "guid-ref-2", "guid-2")
    switched.methods["getRootItem"] = dom2.root_item
    calls = {"count": 0}

    def reacquired():
        calls["count"] += 1
        return dom2.project if calls["count"] == 1 else switched

    dom2.project_class.methods["getActiveProject"] = reacquired
    app2 = SwitchingApp(dom2, ["guid-1", "guid-2"])
    result2 = operations.get_media_frame_rate(project_item_id="item-1", app_factory=lambda: app2)
    assert result2["status"] == "unavailable"
    assert result2["reason"] == "project_changed_during_read"


def test_folder_cast_transport_failure_is_not_reported_as_not_found():
    from adobe.core.errors import TimeoutError as DomTimeoutError

    dom = FakeDom()
    bin_item = dom.bin("b", "bin-1")
    # The target lives only inside the bin. The bin's cast fails with an SDK
    # timeout, exercising the traversal error handler: the target is never
    # reached, so this must be an incomplete scan, not "not found".
    hidden = dom.item("x", "item-1", rate=24)
    dom.add_to_root([bin_item])
    dom.add_to_bin(bin_item, [hidden])

    original_cast = dom._folder_cast

    def failing_cast(project_item):
        if project_item is bin_item:
            raise DomTimeoutError("cast timed out")
        return original_cast(project_item)

    dom.folder_class.methods["cast"] = failing_cast
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("folder_cast_failed")
    assert result["frame_rate"] is None
    assert result["scan_truncated"] is True


def test_root_children_do_not_consume_scan_budget():
    dom = FakeDom()
    # scan_limit=2 covers exactly the two children; the root is not counted.
    items = [dom.item(str(i), f"item-{i}", rate=24) for i in range(2)]
    dom.add_to_root(items)
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(
        project_item_id="item-1", scan_limit=2, app_factory=factory
    )
    assert result["status"] == "available"
    assert result["scanned"] == 2


def test_depth_truncation_is_preserved_after_a_match():
    dom = FakeDom()
    # bins[i] sits at depth i. bins[32] has a child that cannot be traversed,
    # so processing it sets depth_limited; the target at the same depth is
    # matched afterwards and must still report the truncation.
    bins = [dom.bin(str(i), f"bin-{i}") for i in range(33)]
    dom.add_to_root([bins[0]])
    for parent, child in zip(bins[:-1], bins[1:]):
        dom.add_to_bin(parent, [child])
    dom.add_to_bin(bins[32], [dom.item("hidden", "hidden", rate=24)])
    target = dom.item("matched", "target", rate=24)
    dom.add_to_bin(bins[31], [bins[32], target])
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="target", app_factory=factory)
    assert result["status"] == "available"
    assert result["scan_truncated"] is True


def test_deadline_expiry_after_last_scan_is_not_reported_as_not_found():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    # The scan completes the only item after the deadline has passed.
    ticks = iter([0.0, 0.0, 11.0, 12.0])
    result = operations.get_media_frame_rate(
        project_item_id="absent", app_factory=factory, _clock=lambda: next(ticks)
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "time_budget_exceeded"


def test_cleanup_time_counts_against_the_time_budget():
    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])
    _app, factory = make_app(dom)

    now = {"tick": 0.0}

    def clock():
        now["tick"] += 1.0
        return now["tick"]

    original_release = dom.release

    def slow_release(reference):
        # Advance the clock well past the 10 s budget during cleanup.
        now["tick"] += 20.0
        return original_release(reference)

    dom.release = slow_release
    result = operations.get_media_frame_rate(
        project_item_id="item-1", app_factory=factory, _clock=clock
    )
    # A rate read that only finishes because release consumed the remaining
    # budget must not be reported as available.
    assert result["status"] == "unavailable"
    assert result["reason"] == "time_budget_exceeded"
    assert result["frame_rate"] is None


def test_failed_project_refresh_reports_unavailable_not_cached_rate():
    from adobe.core.errors import TimeoutError as DomTimeoutError

    dom = FakeDom()
    item = dom.item("x", "item-1", rate=24)
    dom.add_to_root([item])

    original_active = dom.active_project

    def flaky_active():
        if len(dom.project_class.calls) > 1:
            raise DomTimeoutError("refresh timed out")
        return original_active()

    dom.project_class.methods["getActiveProject"] = flaky_active
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("project_refresh_failed")
    assert result["frame_rate"] is None


# --- Regression for review thread 4874362732 (head b2ba686) ------------------


def test_failed_bin_child_read_keeps_scan_truncated():
    """A getItems() failure leaves unread children and must not look complete."""
    from adobe.core.errors import TimeoutError as DomTimeoutError

    dom = FakeDom()
    bin_item = dom.bin("b", "bin-1")
    hidden = dom.item("x", "item-1", rate=24)
    dom.add_to_root([bin_item])
    dom.add_to_bin(bin_item, [hidden])

    folder = dom._folder_cast(bin_item)

    def failing_get_items():
        raise DomTimeoutError("getItems timed out")

    # The bin is removed from the queue before its children are read; when
    # getItems() fails those children are silently omitted from the search.
    folder.methods["getItems"] = failing_get_items
    _app, factory = make_app(dom)

    result = operations.get_media_frame_rate(project_item_id="item-1", app_factory=factory)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("sdk_error:")
    assert "getItems timed out" in result["reason"]
    assert result["frame_rate"] is None
    assert result["scan_truncated"] is True

    # A failing root getItems() is equally incomplete, and must still be tagged.
    root_dom = FakeDom()
    root_dom.root_item.methods["getItems"] = failing_get_items
    _root_app, root_factory = make_app(root_dom)
    root_result = operations.get_media_frame_rate(
        project_item_id="item-1", app_factory=root_factory
    )
    assert root_result["status"] == "unavailable"
    assert root_result["scan_truncated"] is True

    # A post-match rate failure that omits no work stays untruncated.
    rate_dom = FakeDom()
    rate_item = rate_dom.item(
        "x", "item-1", rate=None, rate_error=DomTimeoutError("getFrameRate timed out")
    )
    rate_dom.add_to_root([rate_item])
    _rate_app, rate_factory = make_app(rate_dom)
    rate_result = operations.get_media_frame_rate(
        project_item_id="item-1", app_factory=rate_factory
    )
    assert rate_result["reason"].startswith("sdk_error:")
    assert rate_result["scan_truncated"] is False

    # A complete miss with no omitted work stays untruncated.
    miss_dom = FakeDom()
    miss_dom.add_to_root([miss_dom.item("a", "a", rate=24)])
    _miss_app, miss_factory = make_app(miss_dom)
    miss_result = operations.get_media_frame_rate(
        project_item_id="absent", app_factory=miss_factory
    )
    assert miss_result["reason"] == "project_item_not_found"
    assert miss_result["scan_truncated"] is False
