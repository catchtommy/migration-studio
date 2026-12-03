"""The event format: every event contract's AsyncAPI spec models its message as the CloudEvents 1.0 envelope of the
integration rules (app/agents/defaults.py, "Event envelope and personal information"), in one of two formats:

1. The payload carries customer PI: `encrypteddata` is the JWE of the whole payload (format, serialization, alg, enc,
   kid, contentType, data) and `data` is `{}`. The plaintext payload's schema is `encrypteddata.data`'s `x-plaintext`.
2. No PI: `encrypteddata` is `{}` and `data` is the payload.

How a spec says it, which the checks read:

    payload:
      type: object
      required: [specversion, id, type, source, subject, time, encrypteddata, data]
      properties:
        specversion: {type: string, const: "1.0"}
        id: {type: string, format: uuid}
        type: {type: string, const: com.acme.loan.loan-approved.v1}
        source: {type: string, const: systems/iprompt}
        subject: {type: string, description: loan/<loanId>}
        time: {type: string, format: date-time}
        encrypteddata: {type: object, maxProperties: 0}          # format 2; format 1: the JWE object, its `data`
        data: {$ref: '#/components/schemas/LoanApprovedPayload'}  #   a string with `x-plaintext`, and data `{}`

A payload field is PI when marked `x-pii: true`; one whose name looks like PI (an email, a phone number, a bank account,
...) must say which it is (`x-pii: true` or `false`). The checks make sure the format follows from the PI fields; what
counts as PI beyond that is the reviewer's."""

import re
from pathlib import Path
from typing import Any

import yaml

ENVELOPE = ("specversion", "id", "type", "source", "subject", "time", "encrypteddata", "data")
SOURCE = "systems/iprompt"
# The JWE attributes of format 1, with the value each must have (None: any).
JWE = {"format": "jwe", "serialization": "compact", "alg": "RSA-OAEP-256", "enc": "A256GCM", "kid": None,
       "contentType": "application/json", "data": None}
_TYPE = re.compile(r"\.v\d+$")
# Field names that look like customer PI (lower case, without `_` and `-`): a field whose name contains one says
# whether it is (x-pii). Names alone don't decide: `userName` in the rules' example is not PI.
_PI_LIKE = ("firstname", "lastname", "surname", "forename", "middlename", "fullname", "customername", "email",
            "phone", "mobile", "telephone", "address", "postcode", "zipcode", "iban", "sortcode", "accountnumber",
            "cardnumber", "dateofbirth", "birthdate", "dob", "nino", "nationalinsurance", "nationalid", "taxid",
            "passport", "drivinglicence", "drivinglicense")


def _resolve(doc: dict, node: Any, depth: int = 0) -> Any:
    """A schema or message with its local `$ref`s followed ({} for one that leads nowhere)."""
    while isinstance(node, dict) and isinstance(node.get("$ref"), str) and depth < 20:
        ref, depth = node["$ref"], depth + 1
        if not ref.startswith("#/"):
            return {}
        target: Any = doc
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            target = target.get(part) if isinstance(target, dict) else None
        node = target if target is not None else {}
    return node if node is not None else {}


def _properties(doc: dict, schema: Any) -> dict[str, Any]:
    """A schema's properties, with those of its `allOf` parts."""
    schema = _resolve(doc, schema)
    if not isinstance(schema, dict):
        return {}
    out = dict(schema.get("properties") or {}) if isinstance(schema.get("properties"), dict) else {}
    for part in schema.get("allOf") or []:
        out.update(_properties(doc, part))
    return out


def _required(doc: dict, schema: Any) -> set[str]:
    schema = _resolve(doc, schema)
    if not isinstance(schema, dict):
        return set()
    out = {str(r) for r in schema.get("required") or [] if isinstance(r, str)}
    for part in schema.get("allOf") or []:
        out |= _required(doc, part)
    return out


def _value(schema: Any) -> Any:
    """The one value a schema allows (its `const`, or a one-value `enum`); None when it allows more."""
    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        return schema["const"]
    enum = schema.get("enum")
    return enum[0] if isinstance(enum, list) and len(enum) == 1 else None


def _empty(doc: dict, schema: Any) -> bool:
    """Whether a schema only allows `{}`."""
    schema = _resolve(doc, schema)
    if not isinstance(schema, dict):
        return False
    if _value(schema) == {}:
        return True
    return schema.get("maxProperties") == 0 or (not _properties(doc, schema)
                                                and schema.get("additionalProperties") is False)


def _fields(doc: dict, schema: Any, prefix: str = "", seen: frozenset = frozenset()) -> list[tuple[str, dict]]:
    """Every field of a payload schema, nested ones and array items included: (dotted path, its schema)."""
    out = []
    for name, sub in _properties(doc, schema).items():
        if isinstance(sub, dict) and isinstance(sub.get("$ref"), str) and sub["$ref"] in seen:
            continue
        resolved = _resolve(doc, sub)
        if not isinstance(resolved, dict):
            continue
        path = f"{prefix}{name}"
        marks = {**resolved, **({k: v for k, v in sub.items() if k != "$ref"} if isinstance(sub, dict) else {})}
        out.append((path, marks))
        refs = seen | ({sub["$ref"]} if isinstance(sub, dict) and isinstance(sub.get("$ref"), str) else set())
        out += _fields(doc, resolved, f"{path}.", refs)
        items = resolved.get("items")
        if isinstance(items, dict):
            out += _fields(doc, items, f"{path}[].", refs)
    return out


def _pi_like(name: str) -> bool:
    plain = re.sub(r"[_\-\s]", "", name.rsplit(".", 1)[-1].replace("[]", "")).lower()
    return any(token in plain for token in _PI_LIKE)


def messages(doc: dict) -> dict[str, dict]:
    """The spec's messages by name: those under components and those the channels define inline."""
    out: dict[str, dict] = {}
    for name, m in ((doc.get("components") or {}).get("messages") or {}).items():
        m = _resolve(doc, m)
        if isinstance(m, dict):
            out[str(name)] = m
    for channel in (doc.get("channels") or {}).values():
        for name, m in ((_resolve(doc, channel) or {}).get("messages") or {}).items():
            resolved = _resolve(doc, m)
            if isinstance(resolved, dict) and not any(resolved is v for v in out.values()):
                out.setdefault(str(name), resolved)
    return out


def message_problems(doc: dict, name: str, message: dict, where: str) -> list[str]:
    """One message against the envelope and its two formats."""
    at = f"{where} message {name}"
    payload = message.get("payload")
    props = _properties(doc, payload)
    if not any(a in props for a in ENVELOPE):  # the bare payload, without its envelope
        return [f"{at}: its payload is not the CloudEvents envelope: give it the properties "
                f"{', '.join(ENVELOPE)} (the integration rules' event envelope), the event's own fields in `data` (or, "
                "with PI, in `encrypteddata`)"]
    out = []
    missing = [a for a in ENVELOPE if a not in props]
    if missing:
        out.append(f"{at}: the envelope lacks {', '.join(missing)}")
    unrequired = [a for a in ENVELOPE if a in props and a not in _required(doc, payload)]
    if unrequired:
        out.append(f"{at}: the envelope's `required` must list {', '.join(unrequired)} (they are always present)")
    for attr, want in (("specversion", "1.0"), ("source", SOURCE)):
        if attr in props and str(_value(_resolve(doc, props[attr]))) != want:
            out.append(f'{at}: `{attr}` must be the const "{want}"')
    if "type" in props:
        value = _value(_resolve(doc, props["type"]))
        if not isinstance(value, str) or not _TYPE.search(value):
            out.append(f"{at}: `type` must be a const naming the event's versioned type, ending in `.v<major>` "
                       f"(e.g. com.acme.loan.loan-approved.v1){f', not {value!r}' if value is not None else ''}")
    if "encrypteddata" not in props or "data" not in props:
        return out

    encrypted = _properties(doc, props["encrypteddata"])
    if encrypted:  # format 1: the JWE of the whole payload
        lacking = [k for k in JWE if k not in encrypted]
        if lacking:
            out.append(f"{at}: `encrypteddata` (format 1, the payload has PI) lacks {', '.join(lacking)}")
        for k, want in JWE.items():
            if want is not None and k in encrypted and _value(_resolve(doc, encrypted[k])) != want:
                out.append(f'{at}: `encrypteddata.{k}` must be the const "{want}"')
        if not _empty(doc, props["data"]):
            out.append(f"{at}: `data` must be `{{}}` (maxProperties: 0) when the payload is encrypted: the payload is "
                       "only in `encrypteddata`, never partly in `data`")
        plain_schema = (_resolve(doc, encrypted.get("data")) or {}).get("x-plaintext") \
            if isinstance(_resolve(doc, encrypted.get("data")), dict) else None
        if not _properties(doc, plain_schema):
            out.append(f"{at}: `encrypteddata.data` must give the plaintext payload's schema in full as its "
                       "`x-plaintext` (the JSON the JWE encrypts), with every PI field marked `x-pii: true`")
            return out
        fields = _fields(doc, plain_schema)
        if not any(f.get("x-pii") is True for _, f in fields):
            out.append(f"{at}: the payload is encrypted but no field is marked `x-pii: true`: mark its PI fields, or, "
                       "when it carries none, use format 2 (`encrypteddata` `{}` and the payload in `data`)")
    else:  # format 2: no PI, the payload in `data`
        if not _empty(doc, props["encrypteddata"]):
            out.append(f"{at}: `encrypteddata` must be `{{}}` (maxProperties: 0) when the payload has no PI, or the "
                       "JWE object (format 1) when it has")
        fields = _fields(doc, props["data"])
        if not fields:
            out.append(f"{at}: `data` must give the payload's schema in full")
        pi = [p for p, f in fields if f.get("x-pii") is True]
        if pi:
            out.append(f"{at}: {', '.join(pi)} {'is' if len(pi) == 1 else 'are'} PI (x-pii) but travel(s) in plain "
                       "`data`: a payload with PI is encrypted as a whole (format 1: `encrypteddata` the JWE, `data` "
                       "`{}`, the payload's schema as `encrypteddata.data`'s `x-plaintext`)")
    unsaid = [p for p, f in fields if "x-pii" not in f and _pi_like(p) and f.get("type") != "boolean"]
    if unsaid:
        out.append(f"{at}: {', '.join(unsaid[:10])} look(s) like personal information: mark each `x-pii: true` (and "
                   "encrypt the payload) or, when it isn't a customer's PI, `x-pii: false`")
    return out


def problems(spec: Path, label: str) -> list[str]:
    """What an event contract's AsyncAPI spec still lacks against the event format ([] when it is fine)."""
    where = f"{label} ({spec.name})"
    try:
        doc = yaml.safe_load(spec.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        return [f"{where}: not readable as YAML ({e.__class__.__name__})"]
    if not isinstance(doc, dict) or not str(doc.get("asyncapi") or "").startswith("3"):
        return [f"{where}: an event's spec is an AsyncAPI 3 document (`asyncapi: 3.0.0`)"]
    found = messages(doc)
    if not found:
        return [f"{where}: defines no message: give the event's message under components.messages"]
    out = []
    for name, message in found.items():
        out += message_problems(doc, name, message, where)
    return out
