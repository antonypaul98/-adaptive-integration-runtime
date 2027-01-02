"""Find what a ``$ref`` points to inside one tool schema.

Follows JSON Schema 2020-12, the MCP default: a reference may be a path, name an
``$anchor``, or use the ``$id`` of a schema in the same document. Nothing is ever
fetched, as the MCP specification requires.
"""
from __future__ import annotations

from collections import deque
from typing import Any, NamedTuple
from urllib.parse import unquote, urldefrag, urljoin

EXTERNAL = 'x-external-reference'  # stands for rules kept at another address
MAPPINGS = ('properties', 'patternProperties', 'dependentSchemas', '$defs', 'definitions')
LITERALS = ('enum', 'const', 'default', 'example', 'examples')


class Target(NamedTuple):
    schema: Any
    base: str  # the address that references inside this schema are relative to
    path: str  # where it is in the document, so two spellings of one target are equal


def _join(base: str, ref: str) -> tuple[str, str]:
    if ref.startswith('#'):  # urljoin loses the base of addresses such as "urn:x"
        return base, ref[1:]
    address, fragment = urldefrag(urljoin(base, ref))
    return address, fragment


class References:
    def __init__(self, root: dict):
        self.bases: dict[int, str] = {}
        self.documents: dict[str, Target] = {'': Target(root, '', '#')}
        self.anchors: dict[tuple[str, str], Target] = {}
        queue = deque([(root, '', '#', False)])
        while queue:
            value, base, path, mapping = queue.popleft()
            if isinstance(value, list):
                queue.extend((v, base, f'{path}/{i}', False) for i, v in enumerate(value))
                continue
            if not isinstance(value, dict):
                continue
            if not mapping:
                base = self._declare(value, base, path)
                self.bases[id(value)] = base
            for key, item in value.items():
                if mapping or key not in LITERALS:
                    token = key.replace('~', '~0').replace('/', '~1')
                    queue.append((item, base, f'{path}/{token}', not mapping and key in MAPPINGS))

    def _declare(self, schema: dict, base: str, path: str) -> str:
        identity = schema.get('$id')
        names = [schema.get('$anchor'), schema.get('$dynamicAnchor')]
        if isinstance(identity, str):
            try:
                address, fragment = _join(base, identity)
            except ValueError:
                address, fragment = base, ''
            names.append(fragment)  # draft 7 writes an anchor as {"$id": "#name"}
            if address != base:
                base = address
                self.documents.setdefault(base, Target(schema, base, path))
        for name in names:
            if isinstance(name, str) and name:
                self.anchors.setdefault((base, name), Target(schema, base, path))
        return base

    def base(self, schema: dict, inherited: str) -> str:
        return self.bases.get(id(schema), inherited)

    def resolve(self, ref: str, base: str) -> Target | str:
        """The target, or its full address if it is outside this document.

        LookupError if it should be in this document but is not.
        """
        try:
            address, fragment = _join(base, ref)
        except ValueError:
            raise LookupError(ref) from None
        if address not in self.documents:
            return f'{address}#{fragment}' if fragment else address
        try:
            return self._inside(address, fragment)
        except LookupError:
            # Some generators write references from the top of the whole document even below an "$id".
            if not ref.startswith('#'):
                raise
            return self._inside('', fragment)

    def _inside(self, address: str, fragment: str) -> Target:
        start = self.documents[address]
        if not fragment:
            return start
        if not fragment.startswith('/'):
            return self.anchors[address, unquote(fragment)]
        schema, base, path = start
        for token in fragment[1:].split('/'):
            token = unquote(token)
            path = f'{path}/{token}'
            token = token.replace('~1', '/').replace('~0', '~')
            try:
                schema = schema[int(token)] if isinstance(schema, list) else schema[token]
            except (TypeError, ValueError):
                raise LookupError(fragment) from None
            base = self.bases.get(id(schema), base)
        return Target(schema, base, path)
