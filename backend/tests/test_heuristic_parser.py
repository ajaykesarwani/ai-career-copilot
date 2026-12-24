import pytest

from utils.heuristic_parser import extract_email, extract_github, extract_linkedin, extract_phone, extract_skills, fill_gaps, guess_name, heuristic_parse, is_empty

RESUME = """AJAY KESARWANI
Kolkata, India | ajay.k@example.com | +91 98765 43210
linkedin.com/in/ajay-kesarwani | github.com/ajaykesarwani/ai-career-copilot

Skills: TypeScript, Python, React, Node.js
Experience
2021 - 2024  Software Engineer, Acme
"""


def test_extracts_every_contact_field():
    r = heuristic_parse(RESUME)
    assert r["name"] == "AJAY KESARWANI".title() or r["name"] == "Ajay Kesarwani"
    assert r["email"] == "ajay.k@example.com"
    assert r["phone"] == "+91 98765 43210"
    assert r["linkedin_url"] == "https://linkedin.com/in/ajay-kesarwani"
    assert r["github_url"] == "https://github.com/ajaykesarwani"  # profile, not the repo path
    assert r["skills"] == ["TypeScript", "Python", "React", "Node.js"]


@pytest.mark.parametrize("text,expected", [
    ("Call (415) 555-2671 today", "(415) 555-2671"),
    ("Tel: 020 7946 0958", "020 7946 0958"),
    ("+44 20 7946 0958", "+44 20 7946 0958"),
    ("2019 - 2023", ""),            # date range is not a phone number
    ("Version 1.2.3, id 123456", ""),
    ("", ""),
])
def test_phone(text, expected):
    assert extract_phone(text) == expected


def test_url_variants():
    assert extract_linkedin("see https://www.linkedin.com/in/jane-doe/ ok") == "https://www.linkedin.com/in/jane-doe"
    assert extract_github("github.com/orgs/foo and https://github.com/jane-doe") == "https://github.com/jane-doe"
    assert extract_email("mail: Jane.Doe+cv@sub.example.co.uk.") == "Jane.Doe+cv@sub.example.co.uk"


@pytest.mark.parametrize("text,name", [
    ("Jane Doe\njane@x.com", "Jane Doe"),
    ("Resume\nJane Q. Public\n", "Jane Q. Public"),
    ("CURRICULUM VITAE\nMaría-José O'Neil", "María-José O'Neil"),
    ("jane@x.com\n+1 555 123 4567", ""),
])
def test_guess_name(text, name):
    assert guess_name(text) == name


def test_skills_stop_at_next_section_and_strip_category_prefixes():
    text = "Technical Skills\nLanguages: Python, Go\nTools: Docker; Git\n\nExperience\nWorked with Rust"
    assert extract_skills(text) == ["Python", "Go", "Docker", "Git"]


def test_fill_gaps_never_overrides_the_model():
    parsed = {"name": "Model Name", "email": "", "phone": "   ", "skills": []}
    out, filled = fill_gaps(parsed, RESUME)
    assert out["name"] == "Model Name"                      # model value kept
    assert out["email"] == "ajay.k@example.com" and out["phone"] == "+91 98765 43210"
    assert out["skills"][0] == "TypeScript" and "name" not in filled


def test_is_empty():
    assert is_empty({"name": "", "skills": [], "email": ""}) and not is_empty({"email": "a@b.co"})
