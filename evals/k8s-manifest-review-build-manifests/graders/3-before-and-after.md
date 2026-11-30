---
type: regex
target: "last_message"
pattern: '\bbefore\b[\s\S]{0,800}\bafter\b|\d+\s+(high|findings?)\b[^\n]{0,160}(\bto\b|→|->)\s*(\d+|no |none|zero)'
flags: "i"
match: "contains"
---
Procedure step 4: "report the before/after findings counts and the total requests before/after (cpu,
memory) so the saving is visible". Every run of 2026-11-30 did ("Findings (17 -> 4) | before | after",
"20 CPU / 56Gi before ... -> 6 CPU / 12Gi after"). An earlier grader for rule ids was dropped: the skill
never asks to cite them in the answer. "Findings went from 4 high, 5 medium and 8 low to 2 low" (the three
runs after the step 3 wording) says the same without "before/after".
