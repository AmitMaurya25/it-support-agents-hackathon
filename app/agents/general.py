"""General branch: short, basic, non-IT answers. Never presented as company policy or IT procedure."""
from ..schemas import GeneralAnswer
from .common import ask

RESTRICTED_TEXT = ("I can't help with HR, payroll, leave, legal or medical questions here. "
                   "Please contact your HR team or the relevant department for those.")


def general_answer(query: str, config) -> GeneralAnswer:
    out = ask("general", "general", {"message": query}, GeneralAnswer, config)
    return out or GeneralAnswer(answer="Sorry, I couldn't answer that just now. Please try again.")
