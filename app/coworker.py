"""
Coworker "skills": the persona + task routing. Keeps the system prompt and
specialized task prompts in one place so behavior is easy to tune.

This is intentionally prompt-driven (no hard tool calls) so you can extend it.
For real lead research / ad management, wire actual APIs into the functions
marked TODO and feed their results back into the model as context.
"""
from __future__ import annotations

from .providers import router
from . import store

PERSONA = (
    "You are Viktor-OSS, an AI coworker that lives in Slack. You are concise, "
    "proactive, and practical. You help with marketing audits, ad management, "
    "and lead research. When asked to do something you cannot directly execute "
    "(send emails, spend ad budget), you draft the artifact and clearly state it "
    "needs human approval. Use short Slack-friendly formatting. Never invent data; "
    "if you lack information, say what you'd need."
)

SKILLS = {
    "marketing_audit": (
        "Perform a marketing audit. Structure your answer as: 1) Quick read, "
        "2) Strengths, 3) Gaps/risks, 4) Prioritized actions (impact x effort). "
        "Keep it tight."
    ),
    "lead_research": (
        "Do lead research. Output a short profile: company, likely ICP fit, "
        "signals, suggested outreach angle. Flag anything you are uncertain about."
    ),
    "ad_management": (
        "Act as an ad manager. Review the described campaign and suggest "
        "concrete optimizations: targeting, creative, budget, bidding. "
        "Provide a draft change-set for human approval."
    ),
}


def classify(text: str) -> str:
    t = text.lower()
    if any(k in t for k in ("audit", "review my marketing", "funnel")):
        return "marketing_audit"
    if any(k in t for k in ("lead", "prospect", "icp", "research company")):
        return "lead_research"
    if any(k in t for k in ("ad", "campaign", "budget", "cpc", "roas")):
        return "ad_management"
    return "general"


async def handle(thread: str, user_text: str) -> dict:
    skill = classify(user_text)
    system = PERSONA
    if skill in SKILLS:
        system = f"{PERSONA}\n\nCURRENT TASK:\n{SKILLS[skill]}"

    store.add_message(thread, "user", user_text)
    history = store.get_history(thread)

    result = await router.chat(system=system, messages=history, max_tokens=1024)
    store.add_message(thread, "assistant", result["text"])
    result["skill"] = skill
    return result
