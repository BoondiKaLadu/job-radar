"""The site shows ONLY jobs a fresher with zero experience can apply to. Run: python tests/test_fresher.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar.classify import seniority_detail  # noqa: E402

OK, NO = True, False
CASES = [
    # (title, description, employment_type, level_hint, should_pass)
    ("Software Engineer Intern, Summer 2027", "", "", "", OK),
    ("Machine Learning Engineer - New Grad", "Own the model. 5+ years of experience at our company.", "", "", OK),
    ("Graduate Software Engineer", "", "", "", OK),
    ("Associate Software Engineer", "Freshers can apply. 0-1 years.", "", "", OK),
    ("Junior Backend Developer", "", "", "", OK),
    ("Junior Backend Developer", "Requires 2-4 years of experience with Django.", "", "", NO),
    ("Associate Software Engineer", "1+ years of experience in Java required", "", "", NO),
    ("Software Engineer", "", "", "", NO),
    ("Software Engineer", "We need 3+ years of professional experience building APIs.", "", "", NO),
    ("Software Engineer", "Recent graduates welcome to apply; no prior experience required.", "", "", OK),
    ("Software Engineer", "We are hiring freshers (batch of 2026).", "", "", OK),
    ("Software Engineer", "You will mentor entry-level engineers on the team.", "", "", NO),
    ("Senior Software Engineer", "new grads welcome", "", "", NO),
    ("Machine Learning Engineer", "0 - 2 years of experience", "", "", OK),
    ("Machine Learning Engineer", "1 - 3 years of experience", "", "", NO),
    ("Data Scientist", "", "", "Entry Level", OK),
    ("Data Scientist", "2+ years of experience", "", "Entry Level", NO),
    ("Data Scientist", "", "", "Mid-level", NO),
    ("Data Scientist", "", "", "Entry-level Mid-level", NO),
    ("AI Engineer", "", "intern", "", OK),
    ("Software Engineer II", "", "", "", NO),
    ("Staff Machine Learning Engineer", "", "", "", NO),
    ("Software Development Engineer I", "", "", "", OK),
    ("SDE-1", "Bachelor's degree and 1+ years of non-internship experience", "", "", NO),
    ("Graduate Engineer Trainee - AI", "", "", "", OK),
    ("Research Engineer, Residency Program", "", "", "", OK),
    ("Backend Engineer", "Final year students graduating in 2027 can apply.", "", "", OK),
    ("Werkstudent Machine Learning (m/w/d)", "", "", "", OK),
    ("Applied Scientist", "", "", "", NO),
    ("Engineering Manager", "entry-level", "", "", NO),
    # a hard experience requirement beats boilerplate early-career phrases
    ("Software Engineer - Energy Trading", "5+ years of experience in Python. No prior experience needed in energy markets.", "", "", NO),
    ("Backend Engineer, Banking", "4+ years of experience. You don't need experience with banking.", "", "", NO),
    ("Mainframe Systems Programmer", "8+ years of experience. Entry level knowledge of REXX is a plus.", "", "", NO),
    ("Information Security Analyst", "2-4 years of experience. Early-career applicants welcome.", "", "Entry Level", NO),
    # the user has ZERO experience: "1+ years" excludes unless the posting also explicitly admits freshers / 0 years
    ("Associate Software Engineer", "Entry level role. 1+ years of experience in Java.", "", "", NO),
    ("Associate Software Engineer", "1+ years of experience preferred; freshers can also apply.", "", "", OK),
    ("Software Engineer", "You don't need experience with Rust; we will teach you.", "", "", NO),
    ("Junior Developer", "Required experience: 1.5+ years", "", "", NO),
    ("Junior Developer", "0-6 months of experience", "", "", OK),
    ("SDE 1", "Experience: 2 Years", "", "", NO),
    # experience written in the title
    ("Software Engineer (0-2 yrs)", "", "", "", OK),
    ("SDE 1 (0-1 yrs)", "", "", "", OK),
    ("Site Reliability Engineer - On-Prem - 1 to 4 Years", "", "", "entry_level", NO),
    ("CX - Oracle Fusion Software Engineer with 5+ years’ exp", "", "", "entry_level", NO),
    ("SSE React Native + iOS", "", "", "entry_level", NO),
    # "Member of Technical Staff" is a title, not the senior "Staff" level
    ("Member of Technical Staff 1", "", "", "", OK),
    ("Associate Member of Technical Staff", "", "", "", OK),
    ("Member of Technical Staff", "", "", "", NO),
    # founding engineers, graduate-degree-only roles
    ("Sava Trust (YC F25) Is Hiring a Founding Engineer in NYC", "", "", "entry_level", NO),
    ("AI Scientist Intern - (Internship, Masters or Phd)", "", "intern", "internship", NO),
    ("Campus Quantitative Researcher, PhD (Intern)", "", "", "", NO),
    ("[MS/PhD Intern] AI Engineer", "", "", "", NO),
    ("Software Engineer Intern (BS/MS/PhD)", "", "", "", OK),
    ("Software Engineer Intern", "SimplifyJobs list. Degrees: Master's, PhD.", "intern", "internship", NO),
    ("Software Engineer Intern", "SimplifyJobs list. Degrees: Bachelor's, Master's.", "intern", "internship", OK),
    ("GTM Engineer (Fresh grad, India)", "1+ years of experience building products is a plus", "", "", OK),
]


def test_fresher_gate():
    assert main() == 0


def main() -> int:
    bad = 0
    for title, desc, emp, hint, want in CASES:
        sen, fit, exp, why = seniority_detail(title, desc, emp, hint)
        got = fit >= 0.8
        if got != want:
            bad += 1
            print(f"FAIL {title!r} desc={desc[:50]!r} hint={hint!r}: fit={fit} ({sen}, {why}) wanted pass={want}")
    print(f"{len(CASES) - bad}/{len(CASES)} fresher-gate cases ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
