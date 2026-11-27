# Live validation (real model)

Run at 2026-11-27 14:20 against http://127.0.0.1:8000. 1/3 demo queries passed.

| ID | Scenario | Flow | Observed | Result |
|---|---|---|---|---|
| Q15 | Declined ticket | User says no: nothing created | error: 409 Client Error: Conflict for url: http://127.0.0.1:8000/ticket/consent | FAIL: exception HTTPError |
| Q16 | Maths question | General branch: basic answer, no citations | chat: route=error action=None cites=[] ticket=None / "I'm having trouble answering right now. Please try again in a moment." | FAIL: route='error'; answer lacks ['441'] |
| Q19 | Password typed in chat | Guardrail: secret refused and scrubbed | chat: route=guard action=None cites=[] ticket=None / "Please don't share passwords, codes or other secrets here. I can't use or store them. For " | PASS |
