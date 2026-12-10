from __future__ import annotations

import re

from jobradar.models import Job

SKILL_TERMS = (
    "python",
    "java",
    "c++",
    "javascript",
    "typescript",
    "sql",
    "machine learning",
    "deep learning",
    "pytorch",
    "tensorflow",
    "react",
    "node.js",
    "fastapi",
    "django",
    "flask",
    "docker",
    "kubernetes",
    "azure",
    "aws",
    "git",
)


def build_referral_message(job: Job, resume: str) -> str:
    resume_text = resume.casefold()
    job_text = f"{job.title} {job.description}".casefold()
    skills = [
        skill
        for skill in SKILL_TERMS
        if re.search(rf"(?<!\w){re.escape(skill)}(?!\w)", resume_text)
        and skill in job_text
    ][:3]
    opening = f"I'm interested in the {job.title} role at {job.company}."
    if skills:
        opening += f" My resume includes relevant work with {', '.join(skills)}."
    return (
        f"Hi, {opening} Would you be open to referring me or sharing the best way "
        "to apply? Thank you!"
    )
