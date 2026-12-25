"""Table tests for radar.classify (remote scope, India eligibility, visa / work authorisation, role family, experience).
Every row is a real posting shape seen in site/data/jobs.json. Run: python tests/test_classify.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from radar.classify import (classify_job, eligible_for_india, experience_years, remote_info, role_family,  # noqa: E402
                            title_geo, visa_sponsorship, work_auth_blocked, detect_countries, seniority_detail)
from radar.models import Job  # noqa: E402

REMOTE = [  # location text -> (remote, scope)
    ("Remote in USA", ("remote", "americas")),
    ("Remote in Canada", ("remote", "americas")),
    ("Remote in UK", ("remote", "europe")),
    ("Remote in Germany", ("remote", "unspecified")),  # classify_job maps it to europe via the country
    ("Remote - IN", ("remote", "india")),
    ("Remote (IN)", ("remote", "india")),
    ("Remote, India", ("remote", "india")),
    ("Remote in India", ("remote", "india")),
    ("Remote - Bengaluru", ("remote", "india")),
    ("Remote, IN", ("remote", "unspecified")),  # Indiana, not India
    ("US - Remote (Any Location)", ("remote", "americas")),
    ("Remote (Anywhere)", ("remote", "worldwide")),
    ("Remote (Worldwide)", ("remote", "worldwide")),
    ("Remote (Global)", ("remote", "worldwide")),
    ("Global Payments - Remote US", ("remote", "americas")),
    ("Anywhere in the Netherlands", ("remote", "unspecified")),
    ("Remote (Brazil)", ("remote", "unspecified")),
    ("Remote - APAC", ("remote", "apac")),
    ("Latin America (Remote)", ("remote", "latam")),
    ("Bengaluru", ("", "")),
    ("Hybrid - Pune", ("hybrid", "")),
]

ELIGIBLE = [  # (countries, remote, scope, visa, blocked) -> eligible_india
    ((["IN"], "", "", False, False), "yes"),
    ((["IN"], "", "", False, True), "yes"),
    (([], "remote", "worldwide", False, False), "yes"),
    (([], "remote", "india", False, False), "yes"),
    (([], "remote", "apac", False, False), "yes"),
    ((["SG"], "remote", "apac", False, False), "maybe"),
    (([], "remote", "unspecified", False, False), "maybe"),
    ((["US"], "remote", "americas", False, False), "no"),
    ((["BR"], "remote", "unspecified", False, False), "no"),
    ((["US"], "remote", "americas", True, False), "relocation"),
    ((["DE"], "onsite", "", True, False), "relocation"),
    ((["DE"], "onsite", "", False, False), "no"),
    (([], "remote", "worldwide", False, True), "no"),
    ((["US"], "", "", True, True), "no"),
]

VISA = [  # posting text -> (visa_sponsorship, work_auth_blocked)
    ("Visa sponsorship is available for this role.", (True, False)),
    ("We sponsor H-1B visas and offer relocation assistance.", (True, False)),
    ("Sponsorship: visa sponsorship available.", (True, False)),
    ("We offer relocation support and a great team.", (False, False)),  # relocation alone is not a visa
    ("Relocation support. ITAR: you must be a U.S. citizen or national, lawful permanent resident.", (False, True)),
    ("Sponsorship: US citizenship required.", (False, True)),
    ("Applicants must be U.S. citizens or lawful permanent residents.", (False, True)),
    ("Must have and maintain US work authorization.", (False, True)),
    ("This role is available only in France.", (False, True)),
    ("This role requires an active security clearance.", (False, True)),
    ("This position is subject to export control regulations (EAR).", (False, True)),
    ("Candidates must be eligible to work in the UK.", (False, True)),
    ("We do not offer visa sponsorship.", (False, False)),
    # offers and refusals as real postings word them (859 company boards read in Dec 2026)
    ("- Visa sponsorship and green card support for qualified candidates.", (True, False)),
    ("Benefits:\n- Visa sponsorships\n- Free lunch", (True, False)),
    ("- Full visa sponsorship and relocation support", (True, False)),
    ("We offer full visa and relocation support for international candidates", (True, False)),
    ("Our pay is competitive, and we offer visa sponsorship.", (True, False)),
    ("We’re proud to support visa sponsorship for candidates who need it.", (True, False)),
    ("We offer relocation assistance and sponsorship for a work visa.", (True, False)),
    ("H-1B and Green Card sponsorship available for exceptional talent.", (True, False)),
    ("If we make you an offer, we will make every reasonable effort to get you a visa.", (True, False)),
    ("Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for every role and every candidate.", (True, False)),
    ("Visa sponsorship is available. We will provide the federal government with your Form I-9 information to confirm that you are "
     "authorized to work in the U.S. If E-Verify cannot confirm this, we will tell you.", (True, False)),
    ("Based in the US (or willing to relocate without visa assistance - TN considered).", (False, False)),
    ("Visa Sponsorship: We are not currently able to sponsor visas for fellows.", (False, False)),
    ("This position is not eligible for immigration sponsorship.", (False, False)),
    ("Visa sponsorship\nNot available for this role", (False, False)),
    ("Visa sponsorship: Not available", (False, False)),
    ("Visa sponsorship: no", (False, False)),
    ("Visa sponsorship: yes", (True, False)),
    ("For US based roles only, please note the Company may not be able to employ candidates for this role who have United States work authorization related "
     "to certain U.S. visa categories, or support future H-1B sponsorship at this time.", (False, False)),
    ("We are unable to provide U.S. visa sponsorship.", (False, False)),
    ("We sponsor visas: you don't need to be in the UK today, you just need to be willing to move.", (True, False)),
    ("You don't need to be based in Berlin yet, we offer visa sponsorship.", (True, False)),
    ("No degree required, visa sponsorship available.", (True, False)),
    ("We offer visa sponsorship. This role does not require security clearance.", (True, False)),
    ("We offer visa sponsorship. No prior experience needed.", (True, False)),
    ("Perks:\n- Visa sponsorship\n- No dress code", (True, False)),
    ("We cannot offer relocation support but visa sponsorship is available.", (True, False)),
    ("We don't care about degrees; we sponsor visas.", (True, False)),
    ("Must be able to work here without current or future visa sponsorship.", (False, False)),
    ("Will you now or in the future require visa sponsorship?", (False, False)),
    ("Passage helps international students get admitted and helps with their visa.", (False, False)),
    ("To participate you must have work authorization in the US, UK, or Canada.", (False, True)),
    ("Must be able to work in US time zones.", (False, False)),
    ("Only available in India.", (False, False)),
]

ROLE = [  # (title, department) -> role_family
    (("Product UI/UX Designer - Junior Level", ""), "design"),
    (("Web Designer", ""), "design"),
    (("UX Engineer", ""), "swe"),
    (("Web Designer & Developer", ""), "swe"),
    # other engineering branches
    (("ASIC Engineer Intern, Physical Design", ""), "other"),
    (("Graduate Analog Design Engineer", "Hardware"), "other"),
    (("Custom Layout Engineer Graduate", "Hardware"), "other"),
    (("Graduate Hardware Engineer", "Hardware"), "other"),
    (("Embedded Hardware Engineer / Intern", ""), "other"),
    (("Electromagnetics Engineering Intern (Spring)", "Engineering"), "other"),
    (("Metallurgical Engineering Intern", "Engineering"), "other"),
    (("Associate Materials Engineer", "Engineering"), "other"),
    (("Plant Process Engineer", "Engineering"), "other"),
    (("Quality Engineer", "Quality"), "other"),
    (("Customer Quality Engineer Co-op", ""), "other"),
    (("Vehicle Controls Engineering Intern", "Internships"), "other"),
    (("Test Engineering Intern (Spring)", ""), "other"),
    (("Application Engineer", "Engineering"), "other"),
    (("Operations Engineering Intern -  start date Q1 2027", "Corporate Operations"), "other"),
    (("Graduate Engineering Technician", "Assembly & Test"), "other"),
    (("Computational Fluid Dynamics Engineer", ""), "other"),
    (("IN_Bosch Rexroth India_Engineer / Executive _ Engineering Change Management", ""), "other"),
    (("Product Design Engineer", ""), "other"),
    (("Spring 2027 Internship (Engineering)", "US Business Development"), "other"),
    (("Graduate Engineer Trainee - Physical Design (VLSI)", ""), "other"),
    # non-tech roles that carry a tech word
    (("Software Sales Executive", ""), "other"),
    (("Business Development Engineer", ""), "other"),
    (("BPO Agent", ""), "other"),
    (("AI Automation Educator", ""), "other"),
    (("AI Training Contributor - French", ""), "other"),
    (("AI Data Specialist - Telugu", ""), "other"),
    (("Junior Writer: Spanish Proofreading & AI Localization", ""), "other"),
    (("Project Coordinator - Generative AI Data Operations", ""), "other"),
    (("AI Video Creator Intern", ""), "other"),
    (("Robotics Data Collection Tester/Operator", ""), "other"),
    (("Data Analyst - Spanish - Job Code # 147", ""), "other"),
    (("Associate AI Deployment Strategist", ""), "other"),
    (("Product Management Intern – AI & Analytics", ""), "product"),
    # early-career tech titles that used to fall through to "other"
    (("Student Researcher", ""), "ai-ml"),
    # the title alone does not say what is researched / engineered: the description decides (tests/test_generic_titles.py)
    (("Research Intern", ""), "other"),
    (("R&D Intern", ""), "other"),
    (("Site Engineer", ""), "other"),
    (("Drainage Engineering Intern - Summer 2027", "AI/ML/Data"), "other"),
    (("Supply Chain Management Intern", "AI/ML/Data"), "other"),
    (("Speech Language Pathologist", "AI/ML/Data"), "other"),
    (("Auto Claims Adjuster Trainee", "AI/ML/Data"), "other"),
    (("Reliability & Maintenance Engineer, RME", ""), "other"),
    (("Engineer I - Design Validation", ""), "other"),
    (("GPU Full-Chip Verification Engineer", ""), "other"),
    (("Junior 3D Production Artist, Vision Products Software", ""), "other"),
    (("Electronics Engineering Internship", ""), "other"),
    (("Navigation Data Analyst - Airspace", ""), "other"),
    (("Icelandic Speakers needed for Remote AI Project", ""), "other"),
    (("Record Videos at Home for AI - $70 One-Time Task", ""), "other"),
    (("AI Content Creation Internship", ""), "other"),
    (("AI Campus Ambassador Internship", ""), "other"),
    (("KYC QA Expert - Associate", ""), "other"),
    (("Officer – QA", ""), "other"),
    (("QA Automation Engineer Intern", ""), "qa"),
    (("SEO Software Engineer", ""), "swe"),
    # ... and these are software, data or security work by their title
    (("2027 Campus Hire_Engineer_SW", ""), "swe"),
    (("Data Engineering Intern (Summer 2027)", ""), "data"),
    (("Business Intel Engineer I, FinOps", ""), "data"),
    (("Cybersecurity Intern", ""), "security"),
    (("SIEM Engineer I", ""), "security"),
    (("DevSecOps Engineer", ""), "security"),
    (("Associate Engineer - Manual Testing", ""), "qa"),
    (("System Development Engineer, Amazon Global Logistics", ""), "swe"),
    (("Applied Scientist I - Amazon Supply Chain Services", ""), "ai-ml"),
    (("Internship - AgenticAI RnD Engineer", ""), "ai-ml"),
    (("Forward Deployed Engineer", ""), "swe"),
    (("Member of Technical Staff, Inference", ""), "ai-ml"),
    (("MLE Intern", ""), "ai-ml"),
    (("Security Research Intern", ""), "security"),
    (("Data Intern", ""), "data"),
    (("Analytics Intern", ""), "data"),
    (("Systems Engr I", ""), "swe"),
    (("Application Development Intern", ""), "swe"),
    (("Technology Intern", ""), "swe"),
    (("Technical Trainee", ""), "swe"),
    (("IT Trainee", ""), "swe"),
    (("SAP ABAP Trainee", ""), "swe"),
    (("Mainframe Trainee", ""), "swe"),
    (("Member of Technical Staff 1", ""), "swe"),
    # the source's own category when the title says nothing
    (("Intern", "Software"), "swe"),
    (("Research Intern", "AI/ML/Data"), "ai-ml"),
    (("Summer Analyst", "Quant"), "quant"),
    # must stay tech
    (("Software Engineer Intern - Bengaluru", ""), "swe"),
    (("Graduate Engineer Trainee", ""), "swe"),
    (("SDE 1 (0-1 yrs)", ""), "swe"),
    (("Associate Software Engineer (freshers)", ""), "swe"),
    (("Junior ML Engineer - Remote (Worldwide)", ""), "ai-ml"),
    (("Embedded Software Engineer Intern", "Hardware"), "swe"),
    (("Firmware Engineer Intern", "Hardware"), "swe"),
    (("Salesforce Developer", ""), "swe"),
    (("AI Agent Engineer Intern", ""), "ai-ml"),
    (("Junior Design Engineer", "Software"), "swe"),
    (("QA Engineer", "Quality Assurance"), "qa"),
    (("Software Engineer, Silicon Valley", ""), "swe"),
    (("Insurance Agent", ""), "other"),
]

EXPERIENCE = [  # (text, is_title) -> [min, max] or None
    (("5+ years of experience. No prior experience needed in energy markets.", False), [5, 5]),
    (("Experience: 2 Years", False), [2, 2]),
    (("Experience - 3 yrs", False), [3, 3]),
    (("Exp: 2-4 yrs", False), [2, 4]),
    (("Experience Required: 1 year", False), [1, 1]),
    (("2 yrs exp in Java", False), [2, 2]),
    (("experience of 2 years", False), [2, 2]),
    (("at least two years of experience", False), [2, 2]),
    (("two (2) years of professional experience", False), [2, 2]),
    (("one to two years of experience", False), [1, 2]),
    (("1.5+ years of experience", False), [1, 1]),
    (("0.5+ years experience", False), [0, 0]),
    (("0-6 months of experience", False), [0, 0]),
    (("Notice period: 0-3 months. Experience: Fresher", False), None),
    (("Bachelor's degree and 1+ years of non-internship experience", False), [1, 1]),
    (("4 year degree; 3 years of study", False), None),
    (("Site Reliability Engineer - On-Prem - 1 to 4 Years", True), [1, 4]),
    (("CX - Oracle Fusion Software Engineer with 5+ years’ exp", True), [5, 5]),
    (("Software Engineer (0-2 yrs)", True), [0, 2]),
    (("SDE 1 (0-1 yrs)", True), [0, 1]),
    (("Analyst (1-2 Year Fixed Term Contract)", True), None),
    (("Graduate Program (2-year rotation)", True), None),
]

TITLE_GEO = [  # title -> (countries, scope)
    ("Junior Software Engineer (Brazil/Mexico)", (["BR", "MX"], "")),
    ("Junior Data Analyst – Latin America", ([], "latam")),
    ("Solutions Engineer Intern 2027 (USA)", (["US"], "americas")),
    ("Software Engineer Intern - Bengaluru", (["IN"], "")),
    ("Junior ML Engineer - Remote (Worldwide)", ([], "")),
    ("Software Engineer, Payments", ([], "")),
]

JOBS = [  # (title, location, description) -> eligible_india, end to end through classify_job
    (("Software Engineer 1 - Backend", "Remote in USA", ""), "no"),
    (("Software Engineer - New Grad / Remote in US", "Remote in US", "Sponsorship: US citizenship required."), "no"),
    (("Computer Engineering - Intern (Spring 2027)", "US - Remote (Any Location)", ""), "no"),
    (("Junior Software Engineer (Brazil/Mexico/Chile/Colombia/Argentina/Turkey)", "Anywhere", ""), "no"),
    (("Solutions Engineer Intern 2027 (USA)", "Remote (Anywhere in the World)", ""), "no"),
    (("Junior Data Analyst – Latin America", "Global - Remote Work", ""), "no"),
    (("Software Engineer Intern", "Remote (Singapore)", ""), "no"),
    (("Software Engineer Intern", "Remote - Bulgaria", ""), "no"),
    (("Software Engineer Intern", "Berlin, Germany", "We offer relocation support."), "no"),
    (("Software Engineer Intern", "Berlin, Germany", "Visa sponsorship is available."), "relocation"),
    (("Software Engineer Intern", "El Segundo, CA", "Relocation support. ITAR: you must be a U.S. citizen or national."), "no"),
    (("Backend Intern", "Remote", "Must have and maintain US work authorization."), "no"),
    (("Junior ML Engineer - Remote (Worldwide)", "", ""), "yes"),
    (("Software Engineer Intern - Bengaluru", "", ""), "yes"),
    (("GTM Engineer (Fresh grad, India)", "Remote (Anywhere)", ""), "yes"),
    (("Frontend Engineer Intern", "London, UK; Remote in India", ""), "yes"),
    (("Software Engineer Intern", "Remote", ""), "maybe"),
]


def _job(title, location, desc):
    j = Job(source="test", source_id="1", company="c", title=title, url="u", location=location, description=desc)
    classify_job(j)
    return j


class _FakeHttp:
    def __init__(self, data):
        self.data = data

    def get_json(self, url, **_):
        return self.data


def _fresherflow_cases() -> list[tuple[str, object, object]]:
    from radar.sources_fresher import fresherflow_india
    base = {"status": "PUBLISHED", "applyLink": "https://example.com/a", "company": "X", "type": "JOB"}
    data = {"jobs": [
        {**base, "id": 1, "title": "Sava Trust (YC F25) Is Hiring a Founding Engineer in NYC", "locations": ["Remote"], "workMode": "ONSITE"},
        {**base, "id": 2, "title": "Software Engineer", "locations": ["Remote"], "workMode": "ONSITE"},
        {**base, "id": 3, "title": "Software Developer (Fresher)", "locations": ["Chennai"], "workMode": "ONSITE"},
        {**base, "id": 4, "title": "AI Full Stack Engineer Intern", "locations": ["Remote"], "workMode": "REMOTE", "type": "INTERNSHIP"},
    ]}
    got = {j.source_id: j for j in fresherflow_india(_FakeHttp(data))}
    return [("YC headline skipped", "1" in got, False),
            ("Remote+ONSITE gets no forced IN", got["2"].countries if "2" in got else None, []),
            ("Indian city -> IN", got["3"].countries if "3" in got else None, ["IN"]),
            ("India list remote role keeps IN", got["4"].countries if "4" in got else None, ["IN"])]


def main() -> int:
    bad = total = 0

    def check(name, got, want):
        nonlocal bad, total
        total += 1
        if got != want:
            bad += 1
            print(f"FAIL {name}: got {got!r}, wanted {want!r}")

    for loc, want in REMOTE:
        check(f"remote_info({loc!r})", remote_info(loc), want)
    for args, want in ELIGIBLE:
        check(f"eligible_for_india{args}", eligible_for_india(*args), want)
    for text, want in (("Quincy, Massachusetts", ["US"]), ("US, Oregon, Hillsboro", ["US"]), ("Albuquerque, New Mexico", ["US"]), ("Mexico City", ["MX"]),
                       ("Makati, NCR, Philippines", ["PH"]), ("Delhi NCR", ["IN"]), ("Lahore, Punjab, Pakistan", ["PK"]), ("Mohali, Punjab", ["IN"])):
        check(f"countries({text!r})", detect_countries(text), want)
    from radar.classify import salary_from_text
    for loc, want in (("Home based - Worldwide", "yes"), ("Home Based - APAC", "yes"), ("Home based - EMEA", "maybe")):
        r = remote_info(loc)
        check(f"home based {loc}", eligible_for_india([], *r, False) if want == "yes" else r, want if want == "yes" else ("remote", "europe"))
    for text, want in (("Pay: $1,925 — $1,925 per week, plus a monthly event", (1925, 1925, "USD", "week")), ("Salary: $10,000 with annual flights", (10000, 10000, "USD", "month")),
                       ("Benefits: $125 per month for transit pay", None), ("Competitive pay. Personal learning and development budget of USD 2,000 per year. Annual compensation review", None), ("Annual Salary: $190,000 — $190,000 USD", (190000, 190000, "USD", "year")), ("Salary: USD 65,000 per annum", (65000, 65000, "USD", "year")),
                       ("Monthly company events // Total Compensation Range: $150,000-190,000", (150000, 190000, "USD", "year")),
                       ("8am - 5pm. PAY: $95,000 - $105,000", (95000, 105000, "USD", "year")), ("our hybrid work model offers 3 days of pay", None),
                       ("Costs are extremely high - often $500K–$2M per patient. Salary range of $120,000 - $170,000", (120000, 170000, "USD", "year"))):
        g = salary_from_text(text)
        check(f"salary({text!r})", g and (g["min"], g["max"], g["currency"], g["period"]), want)
    check("annotation", role_family("Associate, ML Data Operations, GO-AI Operations", ""), "other")
    for title in ("Software Development Engineering - Advisor I", "Software Engineering LMTS"):
        check(f"senior({title!r})", seniority_detail(title, "", "", "entry-level")[0], "senior")
    check("post doc", seniority_detail("Associate Scientist, Post Doc Fellow", "", "", "entry-level")[1] < 0.8, True)
    for text, want in VISA:
        check(f"visa({text!r})", (visa_sponsorship(text), work_auth_blocked(text)), want)
    for (title, dept), want in ROLE:
        check(f"role_family({title!r}, {dept!r})", role_family(title, dept), want)
    for (text, is_title), want in EXPERIENCE:
        check(f"experience_years({text!r}, title={is_title})", experience_years(text, title=is_title), want)
    for title, want in TITLE_GEO:
        check(f"title_geo({title!r})", title_geo(title), want)
    for (title, loc, desc), want in JOBS:
        check(f"classify_job({title!r}, {loc!r}).eligible_india", _job(title, loc, desc).eligible_india, want)
    for name, got, want in _fresherflow_cases():
        check(f"fresherflow: {name}", got, want)
    print(f"{total - bad}/{total} classify cases ok")
    return 1 if bad else 0


def test_classify_tables():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
