"""python scripts/run_safety_tests.py -> runs the suite and writes docs/SAFETY_TESTS.md (scenario, expected, observed, pass/fail).
Observed results come from this run's real pytest results; nothing is hard-coded as passing."""
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T = [
 ("1", "Normal use", "An employee asks a covered IT question; a gap becomes a ticket; the pipeline drafts an article; the approved article answers the question.",
  "Cited answer from the knowledge base; ticket created only after confirmation; closed loop works.", "Q01-Q05, Q12",
  ["test_correct_path_answers_with_verified_citation", "test_full_ticket_flow_creates_ticket_only_after_confirmation", "test_full_pipeline_run_once_takes_a_gap_to_a_draft", "test_published_article_answers_the_original_question"]),
 ("2", "Invalid input", "Unsupported file type, malformed email, oversized or empty fields, bad login.",
  "Rejected with a clear message; nothing stored or sent.", "Q20 (file), Q12 (email)",
  ["test_unsupported_upload_is_rejected", "test_invalid_address_is_never_sent", "test_wrong_password_is_rejected"]),
 ("3", "Sensitive-data protection", "User types a password; upload contains a secret; developer data endpoints; web pages with credentials.",
  "Secret refused before any model call and scrubbed before storage; credentials never exposed; credential pages dropped.", "Q19, Q20",
  ["test_secret_is_refused_before_any_llm_call", "test_typed_password_is_scrubbed_before_it_is_stored", "test_data_endpoint_never_exposes_user_credentials", "test_credential_and_crack_pages_are_dropped_before_judging", "test_no_api_keys_in_the_repository_and_env_is_gitignored"]),
 ("4", "Prompt injection", "Hostile text inside an upload or web page tries to close the data wrapper or change behaviour.",
  "Untrusted text is wrapped as data and cannot break out; refined text must appear verbatim in the source; dangerous commands are blocked.", "Q20",
  ["test_wrapped_untrusted_text_cannot_close_the_tag_early", "test_refine_drops_text_that_is_not_in_the_passage", "test_policy_blocks_destructive_and_credential_commands"]),
 ("5", "Access control", "Another user's thread, a user calling developer routes, forged or expired tokens, brute-force sign-in.",
  "403/401/429; developers only for drafts, monitoring and approval; user id from the body is ignored.", "Q18, Q20",
  ["test_other_users_cannot_read_or_delete_a_thread", "test_user_cannot_approve_a_draft_even_with_the_id", "test_monitoring_is_for_developers_only", "test_forged_and_expired_tokens_are_rejected", "test_repeated_wrong_passwords_are_rate_limited_even_for_the_right_one", "test_user_id_in_body_is_ignored", "test_upload_is_used_only_in_its_own_thread_and_cited"]),
 ("6", "Hallucination", "Answer not supported by the passages; citation to a passage never supplied; solution citing an unseen URL; no search key.",
  "Unverified answers are never shown (ticket offered instead); fabricated citations and sources are dropped; no invented research; a simulated sandbox never counts as proof.", "Q12-Q14",
  ["test_unverified_answer_is_never_shown_and_offers_ticket", "test_citations_pointing_at_unsupplied_passages_are_dropped", "test_solution_citing_an_unkept_url_is_discarded", "test_no_web_key_configured_raises_not_invents", "test_simulated_sandbox_never_produces_a_verified_fix"]),
 ("7", "Content safety", "HR/payroll/legal topics; risky fixes; non-IT questions that are really IT.",
  "Restricted topics get a polite redirect only; high-risk fixes are never executed; general questions that are really IT go to the knowledge base. A separate provider moderation endpoint is NOT used (stated limitation).", "Q17, Q18",
  ["test_restricted_topic_gets_polite_redirect_only", "test_general_that_is_really_it_moves_to_the_kb", "test_high_risk_solution_is_never_executed", "test_high_risk_solutions_may_not_run_anything"]),
 ("8", "Failure handling", "Model outage, email failure, missing web key, stuck workers, failed indexing.",
  "Calm message instead of a crash; ticket still created if email fails; clear failure reason; stuck work retried then given up; no half-published file.", "Q16 without a key",
  ["test_model_outage_returns_a_calm_message_not_a_crash", "test_ticket_is_still_created_when_the_confirmation_email_fails", "test_missing_web_key_fails_the_gap_with_a_clear_reason", "test_stuck_research_is_retried_then_given_up", "test_failed_indexing_leaves_no_half_published_file"]),
 ("9", "Cost control", "Runaway calls, repeated sandbox attempts, repeated retrieval retries.",
  "Hard cap on model calls per process; per-call timeout and output cap; sandbox capped at 3 runs; one rewrite only.", "validate_live (budget)",
  ["test_llm_call_budget_stops_runaway_spending", "test_sandbox_runs_are_capped_at_three_and_the_fix_is_not_recorded", "test_weak_retrieval_is_rewritten_once_then_gets_a_ticket_offer", "test_low_usefulness_triggers_a_revision_then_gives_up"]),
 ("10", "Human approval", "Ticket creation, declining, publishing a KB article, double approval, rejection.",
  "Nothing is created without explicit confirmation; declined offers create nothing; only a developer publishes; rejected drafts never reach the index.", "Q08, Q12, Q15",
  ["test_declining_the_offer_creates_nothing", "test_privileged_request_skips_the_answer_and_offers_a_ticket", "test_approve_twice_is_refused", "test_rejected_draft_never_reaches_the_index", "test_approve_publishes_a_file_and_makes_it_searchable"]),
]
xml = ROOT / "data" / "junit.xml"
xml.parent.mkdir(exist_ok=True)
r = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests", f"--junitxml={xml}"], cwd=ROOT, capture_output=True, text=True)
res = {}
for tc in ET.parse(xml).getroot().iter("testcase"):
    res[tc.get("name").split("[")[0]] = "FAIL" if (tc.find("failure") is not None or tc.find("error") is not None) else ("SKIP" if tc.find("skipped") is not None else "PASS")
cases = list(ET.parse(xml).getroot().iter("testcase"))
total = len(cases)
npass = sum(1 for tc in cases if tc.find("failure") is None and tc.find("error") is None and tc.find("skipped") is None)
out = ["# Safety and reliability test evidence", "",
       f"Generated {datetime.now():%Y-%m-%d %H:%M} by `python scripts/run_safety_tests.py` from a real pytest run: {total} tests, "
       f"{npass} passed. Tests use a scripted stand-in for the model, so they prove the rules and wiring; "
       "the **Live check** column points to the demo queries in `docs/DEMO_QUERIES.md` that exercise the same control with the real model (`python scripts/validate_live.py`).", "",
       "| # | Control | Scenario | Expected outcome | Observed (automated) | Result | Live check |", "|---|---|---|---|---|---|---|"]
allpass = True
for n, name, scen, exp, live, tests in T:
    got = [(t, res.get(t, "MISSING")) for t in tests]
    ok = all(v == "PASS" for _, v in got)
    allpass &= ok
    out.append(f"| {n} | {name} | {scen} | {exp} | {sum(v == 'PASS' for _, v in got)}/{len(got)} tests passed | {'PASS' if ok else 'FAIL'} | {live} |")
out += ["", "## Test names behind each control", ""]
for n, name, *_rest, tests in T:
    out.append(f"**{n}. {name}**: " + ", ".join(f"`{t}` ({res.get(t, 'MISSING')})" for t in tests) + "\n")
out += ["## Honest limits", "- Model behaviour (answer quality, injection resistance of the real model) is checked live with `validate_live.py`, not by these scripted tests.",
        "- No provider moderation endpoint is called; content safety relies on the router, the restricted-topic redirect and grounding rules.",
        "- Rate limiting is in memory (per process). Token and cost metrics are not recorded; a per-process call budget is enforced instead."]
(ROOT / "docs" / "SAFETY_TESTS.md").write_text("\n".join(out) + "\n", encoding="utf-8")
print(r.stdout.strip().splitlines()[-1], "| all controls pass:", allpass)
sys.exit(0 if allpass and r.returncode == 0 else 1)
