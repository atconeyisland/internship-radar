---
name: resume-tailor
description: Tailor a student resume to an internship job description without inventing experience. Use when the user provides a resume and JD and wants verdict, keyword coverage, rewritten bullets, and honest gaps.
---

# Resume Tailor

## Inputs
- Current resume
- Exact job description
- User-confirmed facts only

## Process
1. Extract must-haves, nice-to-haves, and repeated keywords.
2. Map every requirement to resume evidence: covered, weak, or missing.
3. Rewrite only weak or off-target bullets.
4. Reorder content so the top third most directly matches the JD.
5. Keep the resume to one page. Projects belong above coursework for a student.
6. Bullets use action verb + work + technology + measurable outcome. Maximum two lines each.
7. Never invent experience, metrics, tools, dates, or employers. Ask for missing facts or use `[X%]` placeholders.

## Output
1. `Verdict: apply | apply with caveats | skip` — one line explaining why.
2. Keyword coverage table.
3. Before -> after rewritten bullets.
4. Honest gaps, each with one concrete fix.

Lead tersely. No praise or filler.
