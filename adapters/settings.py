"""Preserving edits of the provider fields this harness owns."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


INSTALLER_DEPS = None


class BindingError(ValueError):
    """A route has a conflict or an insufficiently established binding."""


def split_block(text: str, start: str, end: str) -> tuple[str, str | None, str]:
    """Keep line endings and all text outside a complete managed block."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == start]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == end]
    if not starts and not ends:
        return text, None, ""
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise BindingError("malformed or duplicate agent-harness managed block")
    first, last = starts[0], ends[0]
    return "".join(lines[:first]), "".join(lines[first + 1:last]), "".join(lines[last + 1:])


def codex_permission_lines(existing: dict[str, Any], settings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return the Codex permission assignments to write and notes for those the user already set differently."""
    mode = settings.get("workspace")
    reviewer = settings.get("reviewer")
    if mode not in ("profile", "legacy") or reviewer not in ("auto_review", "user", None):
        raise BindingError("record the supported Codex workspace representation and reviewer")
    if "reviewer" not in settings:
        raise BindingError("record a Codex reviewer or explicit null when the field is unsupported")
    profile_key, legacy_key = "default_permissions", "sandbox_mode"
    desired = {"approval_policy": "on-request"}
    if reviewer is not None:
        desired["approvals_reviewer"] = reviewer
    if mode == "profile":
        desired[profile_key], incompatible = ":workspace", legacy_key
    else:
        desired[legacy_key], incompatible = "workspace-write", profile_key
    if incompatible in existing:
        raise BindingError(f"existing Codex {incompatible} conflicts with the selected workspace representation")
    if reviewer is None and "approvals_reviewer" in existing:
        raise BindingError("existing Codex approvals_reviewer requires a supported reviewer")
    lines, notes = [], []
    for key, value in desired.items():
        if key in existing:
            if existing[key] != value:
                notes.append(f"Codex {key} is set to {existing[key]!r} in your config; "
                             f"the harness value {value!r} was not applied")
            continue
        lines.append(f"{key} = {json.dumps(value)}")
    return lines, notes


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BindingError("existing JSON settings contain duplicate object keys")
        result[key] = value
    return result


def _kept_comments(tokens: list[Any]) -> list[Any]:
    """The comments among a node's trailing tokens, which belong to that node."""
    return [token for token in tokens if not isinstance(token, str)]


def _collect_comments(node: Any) -> list[Any]:
    """Collect every comment token attached to or nested inside a json5 AST node in source order."""
    comments: list[Any] = []

    def walk(current: Any) -> None:
        for attr in ("wsc_before", "leading_wsc"):
            comments.extend(_kept_comments(getattr(current, attr, None) or ()))
        if hasattr(current, "key_value_pairs"):
            for key, value in current.key_value_pairs:
                walk(key)
                walk(value)
        elif hasattr(current, "values"):
            for value in current.values:
                walk(value)
        trailing_comma = getattr(current, "trailing_comma", None)
        if trailing_comma is not None:
            walk(trailing_comma)
        comments.extend(_kept_comments(getattr(current, "wsc_after", None) or ()))

    walk(node)
    return comments


def _with_comments(tokens: list[Any], comments: list[Any], ending: str) -> list[Any]:
    """Append rescued comments to a token list, keeping line comments newline-terminated."""
    result = list(tokens)
    if not comments:
        return result
    if not result or not (isinstance(result[-1], str) and result[-1].endswith(("\n", "\r"))):
        result.append(ending)
    for comment in comments:
        result.append(comment)
        result.append(ending)
    return result


def _has_comments(node: Any) -> bool:
    for attr in ("wsc_before", "wsc_after", "leading_wsc"):
        if any(not isinstance(token, str) for token in getattr(node, attr, None) or ()):
            return True
    if hasattr(node, "key_value_pairs"):
        if any(_has_comments(k) or _has_comments(v) for k, v in node.key_value_pairs):
            return True
    elif hasattr(node, "values") and not hasattr(node, "keys"):
        if any(_has_comments(v) for v in node.values):
            return True
    trailing_comma = getattr(node, "trailing_comma", None)
    return trailing_comma is not None and _has_comments(trailing_comma)


class JsonSettings:
    """Edit only new objects, fields, or array items, preserving source tokens."""

    def __init__(self, source: str, path: Path):
        self.source = source
        self.path = path
        self.strict = path.suffix.lower() != ".jsonc"
        self.new = not source
        self.changed = False
        self.created_containers: dict[str, str] = {}
        if self.new:
            self.data: dict[str, Any] = {}
            return
        try:
            import json5
            from importlib.metadata import version
            from json5.dumper import ModelDumper
            from json5.loader import DefaultLoader, ModelLoader
            from json5.model import DoubleQuotedString

            if version("json-five") != "1.1.2":
                raise ImportError("a different json-five version is installed")
        except ImportError as error:
            target = INSTALLER_DEPS or "<state>/installer-deps"
            raise BindingError("existing JSON settings need the pinned parser. Install it into a new folder, then swap it in: "
                               f'python -m pip install --target "{target}.new" -r adapters/requirements-jsonc.txt '
                               f'&& {{ [ ! -e "{target}" ] || {{ rm -r "{target}.old" 2>/dev/null; mv "{target}" "{target}.old"; }}; }} '
                               f'&& {{ mv "{target}.new" "{target}" || {{ mv "{target}.old" "{target}" 2>/dev/null; false; }}; }}') from error

        # json-five 1.1.2 unescapes \xHH and \uHHHH before \\, corrupting strings like ...\x64\...
        class _JsoncLoader(DefaultLoader):
            def load(self, node: Any) -> Any:
                if isinstance(node, DoubleQuotedString) and ("\\x" in node.raw_value or "\\u" in node.raw_value):
                    try:
                        return json.loads(node.raw_value)
                    except ValueError:
                        pass
                return super().load(node)

        self.parser = json5
        self.model_loader = ModelLoader
        self.dumper = ModelDumper
        self.load_model = _JsoncLoader(object_pairs_hook=_unique_object).load
        try:
            strict_data = json.loads(source, object_pairs_hook=_unique_object) if self.strict else None
            self.document = self.parser.loads(source, loader=self.model_loader())
            self.data = strict_data if self.strict else self.load_model(self.document)
        except ValueError as error:
            raise BindingError("existing provider settings do not parse as a unique-key JSON object") from error
        if not isinstance(self.data, dict):
            raise BindingError("provider settings must contain a JSON object")
        if self.parser.dumps(self.document, dumper=self.dumper()) != source:
            raise BindingError("provider settings cannot be edited without rewriting existing content")

    def _node(self, value: Any) -> Any:
        serialized = json.dumps(value, ensure_ascii=True, allow_nan=False)
        return self.parser.loads(serialized, loader=self.model_loader()).value

    def _object(self, keys: tuple[str, ...]) -> tuple[dict[str, Any], Any]:
        data, model = self.data, None if self.new else self.document.value
        for index, key in enumerate(keys):
            if key not in data:
                self._add_field(data, model, key, {}, index)
                self.created_containers.setdefault(json.dumps(list(keys[:index + 1])), "object")
            if not isinstance(data[key], dict):
                raise BindingError(f"existing {'.'.join(keys[:index + 1])} must be an object")
            data = data[key]
            if model is not None:
                model = self._field(model, key)
        return data, model

    def _field(self, model: Any, key: str) -> Any:
        for candidate, value in model.key_value_pairs:
            if self.load_model(candidate) == key:
                return value
        raise BindingError(f"could not locate JSON setting {key} in the source")

    def has_comments(self, keys: tuple[str, ...] = ()) -> bool:
        if self.new:
            return False
        if not keys:
            return _has_comments(self.document) or _has_comments(self.document.value)
        data, model = self.data, self.document.value
        for key in keys[:-1]:
            if not isinstance(data, dict) or key not in data:
                return False
            data = data[key]
            model = self._field(model, key)
        if not isinstance(data, dict) or keys[-1] not in data:
            return False
        for candidate, value in model.key_value_pairs:
            if self.load_model(candidate) == keys[-1]:
                return _has_comments(candidate) or _has_comments(value)
        return False

    def _add_field(self, data: dict[str, Any], model: Any, key: str, value: Any, depth: int) -> None:
        if model is not None:
            field = self._node({key: value})
            new_key, new_value = field.key_value_pairs[0]
            ending = "\r\n" if "\r\n" in self.source else "\n"
            indent = ending + "  " * (depth + 1)
            new_key.wsc_before = [indent]
            new_value.wsc_before = [" "]
            if model.trailing_comma is None:
                if model.keys:
                    prev_after = model.values[-1].wsc_after
                    if prev_after:
                        if any(not isinstance(token, str) for token in prev_after):
                            trimmed = list(prev_after)
                            if isinstance(trimmed[-1], str):
                                trimmed[-1] = trimmed[-1].rstrip(" \t")
                                if not trimmed[-1]:
                                    trimmed.pop()
                            new_key.wsc_before = [*trimmed, indent]
                        model.values[-1].wsc_after = []
                new_value.wsc_after = [ending + "  " * depth]
            model.keys.append(new_key)
            model.values.append(new_value)
        data[key] = value
        self.changed = True

    def replace(self, keys: tuple[str, ...], desired: Any) -> None:
        """Set a value the binding explicitly owns, replacing any earlier value in place."""
        data, model = self._object(keys[:-1])
        key = keys[-1]
        if key not in data:
            self._add_field(data, model, key, desired, len(keys) - 1)
            return
        if type(data[key]) is type(desired) and data[key] == desired:
            return
        if model is not None:
            index = next((i for i, candidate in enumerate(model.keys) if self.load_model(candidate) == key), None)
            if index is None:
                raise BindingError(f"could not locate JSON setting {'.'.join(keys)} in the source")
            previous = model.values[index]
            node = self._node(desired)
            node.wsc_before, node.wsc_after = previous.wsc_before, previous.wsc_after
            model.values[index] = node
        data[key] = desired
        self.changed = True

    def _preserve_removed_comments(self, model: Any, index: int, comments: list[Any]) -> None:
        if not comments:
            return
        ending = "\r\n" if "\r\n" in self.source else "\n"
        if hasattr(model, "keys"):
            if not model.keys:
                model.leading_wsc = _with_comments(getattr(model, "leading_wsc", None) or [], comments, ending)
            elif index < len(model.keys):
                model.keys[index].wsc_before = _with_comments([], comments, ending) + list(
                    model.keys[index].wsc_before
                )
            else:
                model.values[-1].wsc_after = _with_comments(
                    _kept_comments(model.values[-1].wsc_after), comments, ending
                )
        else:
            if not model.values:
                model.leading_wsc = _with_comments(getattr(model, "leading_wsc", None) or [], comments, ending)
            elif index < len(model.values):
                model.values[index].wsc_before = _with_comments([], comments, ending) + list(
                    model.values[index].wsc_before
                )
            else:
                model.values[-1].wsc_after = _with_comments(
                    _kept_comments(model.values[-1].wsc_after), comments, ending
                )

    def remove(self, keys: tuple[str, ...]) -> None:
        """Delete a field the binding wrote earlier, keeping the surrounding source tokens."""
        data, model = self.data, None if self.new else self.document.value
        for key in keys[:-1]:
            if not isinstance(data, dict) or key not in data:
                return
            data = data[key]
            if model is not None:
                model = self._field(model, key)
        key = keys[-1]
        if not isinstance(data, dict) or key not in data:
            return
        if model is not None:
            index = next((i for i, candidate in enumerate(model.keys) if self.load_model(candidate) == key), None)
            if index is None:
                raise BindingError(f"could not locate JSON setting {'.'.join(keys)} in the source")
            removed_key, removed = model.keys[index], model.values[index]
            comments = _collect_comments(removed_key) + _collect_comments(removed)
            del model.keys[index], model.values[index]
            if model.keys and index == len(model.keys) and model.trailing_comma is None and not comments:
                model.values[-1].wsc_after = _kept_comments(model.values[-1].wsc_after) + removed.wsc_after
            elif model.keys and 0 < index < len(model.keys):
                prev_after = model.values[index - 1].wsc_after
                if prev_after and all(isinstance(token, str) and not token.strip() for token in prev_after):
                    model.values[index - 1].wsc_after = []
            if not model.keys:
                if model.trailing_comma is not None:
                    comments.extend(_collect_comments(model.trailing_comma))
                model.trailing_comma = None
            self._preserve_removed_comments(model, index, comments)
        del data[key]
        self.changed = True

    def remove_item(self, keys: tuple[str, ...], index: int) -> None:
        """Delete one array element the binding inserted earlier, keeping the surrounding tokens."""
        data, model = self._object(keys[:-1])
        values = data[keys[-1]]
        if model is not None:
            array = self._field(model, keys[-1])
            removed = array.values[index]
            comments = _collect_comments(removed)
            del array.values[index]
            if array.values and index == len(array.values) and array.trailing_comma is None and not comments:
                array.values[-1].wsc_after = _kept_comments(array.values[-1].wsc_after) + removed.wsc_after
            if not array.values:
                if array.trailing_comma is not None:
                    comments.extend(_collect_comments(array.trailing_comma))
                array.trailing_comma = None
            self._preserve_removed_comments(array, index, comments)
        del values[index]
        self.changed = True

    def array(self, keys: tuple[str, ...], desired: list[Any]) -> None:
        if not desired:
            return
        data, model = self._object(keys[:-1])
        key = keys[-1]
        if key not in data:
            self._add_field(data, model, key, desired.copy(), len(keys) - 1)
            self.created_containers.setdefault(json.dumps(list(keys)), "array")
            return
        values = data[key]
        if not isinstance(values, list):
            raise BindingError(f"existing {'.'.join(keys)} must be an array")
        missing = [item for item in desired if item not in values]
        if not missing:
            return
        position = len(values)
        values[position:position] = missing
        if model is not None:
            array = self._field(model, key)
            additions = self._node(missing).values
            ending = "\r\n" if "\r\n" in self.source else "\n"
            for item in additions:
                item.wsc_before = [ending + "  " * (len(keys) + 1)]
            if position == len(array.values) and array.trailing_comma is None:
                additions[-1].wsc_after = [ending + "  " * len(keys)]
            array.values[position:position] = additions
        self.changed = True

    def render(self) -> str:
        if not self.changed:
            return self.source
        if self.new:
            return json.dumps(self.data, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
        text = self.parser.dumps(self.document, dumper=self.dumper())
        try:
            if self.strict:
                check = json.loads(text, object_pairs_hook=_unique_object)
            else:
                check = self.load_model(self.parser.loads(text, loader=self.model_loader()))
        except ValueError as error:
            raise BindingError("staged provider settings do not parse") from error
        if check != self.data:
            raise BindingError("staged provider settings differ from the selected edits")
        return text
