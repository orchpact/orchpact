"""Parse the portable Orchflow source language into the V1 workflow definition."""

from dataclasses import dataclass
import json
import re


MAX_BYTES = 2 * 1024 * 1024
MAX_DEPTH = 64
BARE_WORD = re.compile(r"[A-Za-z_$](?:(?!->)[A-Za-z0-9_.$@<>-])*")
_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)(?![A-Za-z0-9_.$@<>])")
_TRIVIA = re.compile(r"(?:[ \t\r\n]+|\#[^\r\n]*)+")
_DECODER = json.JSONDecoder()
_FLOW_FIELDS = {"inputs", "output", "entry", "effects", "requires_event"}


class FlowSyntaxError(ValueError):
    """A diagnostic positioned in the original text, counting Unicode code points."""

    def __init__(self, line, column, message):
        self.line, self.column = line, column
        super().__init__(f"line {line}, column {column}: {message}")


@dataclass(frozen=True)
class _Token:
    kind: str
    value: object
    line: int
    column: int

    def error(self, message):
        return FlowSyntaxError(self.line, self.column, message)


def _position_after(text, start, end, line, column):
    breaks = text.count("\n", start, end) + text.count("\r", start, end) - text.count("\r\n", start, end)
    if not breaks:
        return line, column + end - start
    last_break = max(text.rfind("\r", start, end), text.rfind("\n", start, end))
    return line + breaks, end - last_break


def _tokens(text):
    pos, line, column = 0, 1, 1
    while pos < len(text):
        skip = _TRIVIA.match(text, pos)
        if skip:
            end = skip.end()
            line, column = _position_after(text, pos, end, line, column)
            pos = end
            continue

        char = text[pos]
        if text.startswith("->", pos):
            end, kind, value = pos + 2, "->", "->"
        elif char in "{}()[]=,":
            end, kind, value = pos + 1, char, char
        elif text.startswith('"""', pos):
            delimiter = text.find('"""', pos + 3)
            if delimiter < 0:
                raise FlowSyntaxError(line, column, "unterminated triple-quoted string")
            value = text[pos + 3:delimiter]
            end, kind = delimiter + 3, "raw"
        elif char == '"':
            try:
                value, end = _DECODER.raw_decode(text, pos)
                value.encode("utf-8")
            except json.JSONDecodeError as exc:
                loc = _position_after(text, pos, exc.pos, line, column)
                raise FlowSyntaxError(*loc, exc.msg) from None
            except UnicodeEncodeError:
                raise FlowSyntaxError(line, column, "invalid Unicode in string") from None
            kind = "string"
        elif match := BARE_WORD.match(text, pos):
            end, kind, value = match.end(), "word", match.group()
        elif match := _INTEGER.match(text, pos):
            try:
                value = int(match.group())
            except ValueError:
                raise FlowSyntaxError(line, column, "integer is too long") from None
            end, kind = match.end(), "integer"
        else:
            raise FlowSyntaxError(line, column, f"unexpected character {char!r}")
        yield _Token(kind, value, line, column)
        if kind == "raw":
            line, column = _position_after(text, pos, end, line, column)
        else:
            column += end - pos
        pos = end
    yield _Token("end", None, line, column)


class _Parser:
    def __init__(self, text):
        self.tokens = _tokens(text)
        self.current = next(self.tokens)
        self.depth = 0

    def advance(self):
        token = self.current
        self.current = next(self.tokens)
        return token

    def take(self, kind):
        if self.current.kind != kind:
            raise self.current.error(f"expected {kind!r}")
        return self.advance().value

    def word(self, value):
        return self.current.kind == "word" and self.current.value == value

    def keyword(self, value):
        if not self.word(value):
            raise self.current.error(f"expected {value!r}")
        self.advance()

    def symbol(self):
        if self.current.kind not in ("word", "string"):
            raise self.current.error("expected a name or quoted string")
        return self.advance().value

    def string(self):
        if self.current.kind not in ("string", "raw"):
            raise self.current.error("expected a quoted string")
        return self.advance().value

    def open(self, opening):
        if self.depth >= MAX_DEPTH:
            raise self.current.error(f"maximum nesting depth is {MAX_DEPTH}")
        self.take(opening)
        self.depth += 1

    def close(self, closing):
        self.take(closing)
        self.depth -= 1

    def group(self, opening, closing):
        """Yield once per item, leaving nested delimiters to the item's parser."""
        self.open(opening)
        while self.current.kind != closing:
            if self.current.kind == "end":
                raise self.current.error(f"expected closing {closing!r}")
            yield
            if self.current.kind == ",":
                self.advance()
        self.close(closing)

    def key(self, mapping):
        token = self.current
        key = self.symbol()
        if key in mapping:
            raise token.error(f"duplicate name {key!r}")
        return key

    def mapping(self, opening="{", closing="}"):
        result = {}
        for _ in self.group(opening, closing):
            key = self.key(result)
            self.take("=")
            result[key] = self.value()
        return result

    def value(self):
        if self.current.kind == "{":
            return self.mapping()
        if self.current.kind == "[":
            return [self.value() for _ in self.group("[", "]")]
        if self.current.kind in ("integer", "raw"):
            return self.advance().value
        if self.word("true") or self.word("false"):
            return self.advance().value == "true"
        return self.symbol()

    def edge(self):
        self.take("->")
        return {"to": self.symbol(), "args": self.mapping("(", ")")}

    def node(self):
        node = {}
        if self.current.kind == "(":
            node["params"] = self.mapping("(", ")")
        self.open("{")
        token = self.current
        opcode = self.take("word")
        if opcode == "CALL":
            body = {"target": self.symbol(), "args": self.mapping("(", ")")}
            if self.word("prompt"):
                self.advance()
                body["prompt"] = self.symbol()
            if self.word("result"):
                self.advance()
                body["result"] = self.mapping()
            node[opcode], node["next"] = body, self.edge()
        elif opcode == "MATCH":
            node[opcode] = self.symbol()
            cases = {}
            for _ in self.group("{", "}"):
                case = self.key(cases)
                cases[case] = self.edge()
            node["cases"] = cases
        elif opcode == "AWAIT":
            node[opcode] = {"form": self.symbol(), "subject": self.mapping()}
            if self.word("channel"):
                self.advance()
                node[opcode]["channel"] = self.symbol()
            if self.word("interaction"):
                self.advance()
                node[opcode]["interaction"] = self.mapping()
            node["next"] = self.edge()
        elif opcode == "ACCEPT":
            candidate = self.symbol()
            self.keyword("evidence")
            evidence = self.symbol()
            self.keyword("policy")
            node[opcode] = {"candidate": candidate, "evidence": evidence, "policy": self.symbol()}
            node["next"] = self.edge()
        elif opcode == "RETURN":
            node[opcode] = self.symbol()
        else:
            raise token.error(f"unknown instruction {opcode!r}")
        self.close("}")
        return node

    def flow(self):
        nodes = {}
        flow = {"nodes": nodes}
        for _ in self.group("{", "}"):
            if self.word("node"):
                self.advance()
                key = self.key(nodes)
                nodes[key] = self.node()
            else:
                token = self.current
                key = self.key(flow)
                if key not in _FLOW_FIELDS:
                    raise token.error(f"unknown flow field {key!r}")
                self.take("=")
                flow[key] = self.value()
        return flow

    def document(self):
        self.keyword("orchflow")
        version = self.current
        if self.take("integer") != 1:
            raise version.error("unsupported Orchflow version")
        source = {"format": "orchpact.v1", "types": {}, "resources": {}, "prompts": {}, "workflows": {}}
        sections = {"type": "types", "resource": "resources", "prompt": "prompts", "flow": "workflows"}
        while self.current.kind != "end":
            token = self.current
            kind = self.take("word")
            if kind in sections:
                section = source[sections[kind]]
                name = self.key(section)
                if kind == "flow":
                    section[name] = self.flow()
                elif kind == "prompt":
                    self.take("=")
                    section[name] = self.string()
                else:
                    section[name] = self.mapping()
            elif kind == "use":
                imports = source.setdefault("imports", {})
                alias = self.key(imports)
                imports[alias] = self.mapping()
            elif kind in ("app", "plugin", "budget", "review", "policies", "presentation"):
                section = "application" if kind == "app" else kind
                if section in source:
                    raise token.error(f"duplicate declaration {kind!r}")
                if kind in ("app", "plugin"):
                    name = self.symbol()
                    fields = self.mapping()
                    if "id" in fields:
                        raise token.error(f"{kind} declares its id in the header")
                    source[section] = {"id": name, **fields}
                else:
                    source[section] = self.mapping()
            else:
                raise token.error(f"unknown declaration {kind!r}")
        if "application" in source and "plugin" in source:
            raise self.current.error("choose one app or plugin declaration")
        if "application" not in source and "plugin" not in source:
            raise self.current.error("missing required application declaration")
        if not source["workflows"]:
            raise self.current.error("expected at least one flow")
        return source


def parse(text: str) -> dict:
    """Read a UTF-8 Orchflow document. Compilation checks its executable contract."""
    if not isinstance(text, str):
        raise FlowSyntaxError(1, 1, "expected text")
    if len(text) > MAX_BYTES:
        raise FlowSyntaxError(1, 1, f"file exceeds {MAX_BYTES} UTF-8 bytes")
    try:
        byte_length = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        loc = _position_after(text, 0, exc.start, 1, 1)
        raise FlowSyntaxError(*loc, "invalid Unicode") from None
    if byte_length > MAX_BYTES:
        raise FlowSyntaxError(1, 1, f"file exceeds {MAX_BYTES} UTF-8 bytes")
    return _Parser(text).document()
