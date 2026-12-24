"""Programme-name titles ('Grad Intern') take their role family from the description."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar.classify import is_generic_title, role_family  # noqa: E402

SW = "You will write software in Python and Java and learn algorithms on our backend team."
ML = "Work on machine learning models, deep learning and LLMs with our applied science team in Python."
HW = "Circuit design, analog layout, VLSI and RTL verification in our semiconductor lab."
CASES = [
    ("Intern", SW, "swe"), ("College Intern", SW, "swe"), ("(IND) Grad Intern - No Work Experience", SW, "swe"),
    ("Applied Sciences INTERN", ML, "ai-ml"), ("2027 Campus Hire", ML, "ai-ml"), ("Intern", HW, "other"),
    ("Intern", "", "other"), ("Marketing Intern", SW, "other"), ("HR Intern", SW, "other"),
    ("Summer Intern - Finance", SW, "other"), ("Software Engineer Intern", "", "swe"),
    ("Research Intern", ML, "ai-ml"), ("R&D Intern", SW, "swe"), ("Product Engineer", SW, "swe"), ("Engineer I", SW, "swe"),
    ("Product Engineer", HW, "other"), ("Engineer Trainee", "", "other"),
    ("Engineering Intern", "Prepare drawings in AutoCAD and Revit, visit construction sites, use software such as MS Office.", "other"),
]
bad = 0
for title, desc, want in CASES:
    got = role_family(title, "", desc)
    if got != want:
        bad += 1
        print(f"FAIL {title!r}: {got} != {want}")
assert is_generic_title("Graduate Trainee") and not is_generic_title("Data Analyst Intern")
if bad:
    sys.exit(1)
print(f"{len(CASES)}/{len(CASES)} generic-title cases ok")
