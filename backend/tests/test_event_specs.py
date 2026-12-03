"""The event format: the CloudEvents envelope, with the payload encrypted as a whole when it carries customer PI
(format 1) and in plain `data` when it doesn't (format 2)."""

from app import contracts_store as cs
from app import event_specs
from app.agents.stub import sample_asyncapi

HEAD = """asyncapi: 3.0.0
info: {title: Loan approved, version: "1"}
channels:
  loanEvents:
    address: loan-events
    messages:
      LoanApproved: {$ref: '#/components/messages/LoanApproved'}
operations:
  publishLoanApproved:
    action: send
    channel: {$ref: '#/channels/loanEvents'}
components:
  messages:
    LoanApproved:
      payload:
        type: object
        required: [specversion, id, type, source, subject, time, encrypteddata, data]
        properties:
          specversion: {type: string, const: "1.0"}
          id: {type: string, format: uuid}
          type: {type: string, const: com.acme.loan.loan-approved.v1}
          source: {type: string, const: systems/iprompt}
          subject: {type: string}
          time: {type: string, format: date-time}
"""
PLAIN = HEAD + """          encrypteddata: {type: object, maxProperties: 0}
          data: {$ref: '#/components/schemas/Payload'}
  schemas:
    Payload:
      type: object
      properties:
        customerRef: {type: string}
        userDetails:
          type: object
          properties:
            userName: {type: string}
"""
ENCRYPTED = HEAD + """          encrypteddata:
            type: object
            properties:
              format: {const: jwe}
              serialization: {const: compact}
              alg: {const: RSA-OAEP-256}
              enc: {const: A256GCM}
              kid: {type: string}
              contentType: {const: application/json}
              data:
                type: string
                x-plaintext: {$ref: '#/components/schemas/Payload'}
          data: {type: object, maxProperties: 0}
  schemas:
    Payload:
      type: object
      properties:
        customerRef: {type: string}
        email: {type: string, x-pii: true}
        accounts:
          type: array
          items:
            type: object
            properties:
              sortCode: {type: string, x-pii: true}
"""


def check(tmp_path, text):
    f = tmp_path / "loan.loan-approved.yaml"
    f.write_text(text, encoding="utf-8")
    return event_specs.problems(f, "event loan.loan-approved")


def test_both_formats_pass(tmp_path):
    assert check(tmp_path, PLAIN) == []  # the rules' own example: userName isn't PI
    assert check(tmp_path, ENCRYPTED) == []


def test_pi_in_plain_data_must_be_encrypted(tmp_path):
    found = check(tmp_path, PLAIN.replace("customerRef: {type: string}", "customerRef: {type: string}\n"
                                          "        email: {type: string, x-pii: true}"))
    assert len(found) == 1 and "email is PI (x-pii) but travel(s) in plain `data`" in found[0]


def test_an_encrypted_payload_without_pi_uses_the_plain_format(tmp_path):
    text = ENCRYPTED.replace("email: {type: string, x-pii: true}", "status: {type: string}") \
        .replace("sortCode: {type: string, x-pii: true}", "kind: {type: string}")
    assert any("no field is marked `x-pii: true`" in p for p in check(tmp_path, text))


def test_the_jwe_object_and_empty_data_of_the_encrypted_format(tmp_path):
    text = ENCRYPTED.replace("alg: {const: RSA-OAEP-256}", "alg: {const: RSA1_5}") \
        .replace("              kid: {type: string}\n", "") \
        .replace("          data: {type: object, maxProperties: 0}", "          data: {$ref: '#/components/schemas/Payload'}")
    found = check(tmp_path, text)
    assert any("`encrypteddata` (format 1, the payload has PI) lacks kid" in p for p in found)
    assert any('`encrypteddata.alg` must be the const "RSA-OAEP-256"' in p for p in found)
    assert any("`data` must be `{}`" in p for p in found)
    assert check(tmp_path, ENCRYPTED.replace("                x-plaintext: {$ref: '#/components/schemas/Payload'}\n",
                                             ""))[0].endswith("with every PI field marked `x-pii: true`")


def test_the_envelope_attributes(tmp_path):
    text = PLAIN.replace("source: {type: string, const: systems/iprompt}", "source: {type: string}") \
        .replace("com.acme.loan.loan-approved.v1", "com.acme.loan.loan-approved") \
        .replace("          subject: {type: string}\n", "") \
        .replace("required: [specversion, id, type, source, subject, time, encrypteddata, data]",
                 "required: [specversion, id, type, source, time, data]")
    found = check(tmp_path, text)
    assert any("the envelope lacks subject" in p for p in found)
    assert any("`required` must list encrypteddata" in p for p in found)
    assert any('`source` must be the const "systems/iprompt"' in p for p in found)
    assert any("ending in `.v<major>`" in p and "'com.acme.loan.loan-approved'" in p for p in found)
    assert any("not the CloudEvents envelope" in p for p in check(tmp_path, HEAD.split("      payload:")[0] +
                                                                      "      payload: {type: object, properties: "
                                                                      "{loanId: {type: string}}}\n"))


def test_fields_that_look_like_pi_say_whether_they_are(tmp_path):
    text = PLAIN.replace("customerRef: {type: string}", "customerRef: {type: string}\n"
                         "        dateOfBirth: {type: string}\n        branchAddress: {type: string, x-pii: false}\n"
                         "        emailVerified: {type: boolean}")
    found = check(tmp_path, text)
    assert len(found) == 1 and "dateOfBirth look(s) like personal information" in found[0]


def test_not_an_asyncapi_3_document(tmp_path):
    assert "AsyncAPI 3 document" in check(tmp_path, "openapi: 3.1.0\n")[0]
    assert "defines no message" in check(tmp_path, "asyncapi: 3.0.0\ninfo: {title: x, version: '1'}\n")[0]


def test_the_stub_samples_follow_the_format(tmp_path):
    assert check(tmp_path, sample_asyncapi("t", "loan", "approve-loan")) == []


def test_event_contracts_are_checked_where_they_are_defined(tmp_path):
    (tmp_path / "contracts/events").mkdir(parents=True)
    (tmp_path / "contracts/events/loan.loan-approved.yaml").write_text(
        PLAIN.replace("com.acme.loan.loan-approved.v1", "loan-approved"), encoding="utf-8")
    contracts = [{"key": "loan.loan-approved", "kind": "event", "spec": "contracts/events/loan.loan-approved.yaml"},
                 {"key": "x.reused", "kind": "event", "reuse": True, "spec": "contracts/events/loan.loan-approved.yaml"},
                 {"key": "x.api", "kind": "api", "spec": "contracts/events/loan.loan-approved.yaml"}]
    found = cs._event_spec_problems(tmp_path, contracts, cs.DECISIONS_FILE)
    assert len(found) == 1 and found[0].startswith("integration-decisions.yaml: event loan.loan-approved")
