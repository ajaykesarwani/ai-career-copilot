"""
Golden set for offline ranking evaluation.

Three domains, six candidates each, graded relevance 0–3 per query. Each domain contains a
*keyword trap*: a candidate whose skills list names the queried technology but whose actual
role/summary shows they don't do that work (relevance 0). A good ranker must not put them near
the top; a naive keyword matcher does.

Toy 4-d vectors stand in for embeddings: [frontend, project-mgmt, finance, devops]. They let the
harness exercise the dense + fusion code paths deterministically with no API. They are
illustrative — real embedding quality must be measured on real résumés and real recruiter labels.
"""

from __future__ import annotations

from typing import Any

F, P, M, D = 0, 1, 2, 3  # vector axes


def v(**axes: float) -> list[float]:
    out = [0.0, 0.0, 0.0, 0.0]
    for k, val in axes.items():
        out[{"f": F, "p": P, "m": M, "d": D}[k]] = val
    return out


def cand(cid, name, title, summary, skills, projects=(), role=None, skill_vec=None, years=5, current=True, end=2026):
    return {
        "id": cid, "name": name, "title": title, "summary": summary, "skills": list(skills),
        "projects": list(projects), "education": "", "years_exp": years, "email": "", "linkedin_url": "",
        "location": "", "source_file": f"{cid}.pdf", "source_files": [f"{cid}.pdf"],
        "roles": [{"start_year": end - years, "end_year": end, "is_current": current, "text": title}],
        "raw_text": summary,
        "_vec": {"role": role, "skills": skill_vec if skill_vec is not None else role},
    }


SCENARIOS: list[dict[str, Any]] = [
    {
        "name": "frontend",
        "query": "Senior React frontend engineer with TypeScript and Next.js",
        "query_vec": v(f=1.0),
        "relevance": {"f1": 3, "f2": 2, "f3": 2, "f4": 0, "f5": 1, "f6": 1},
        "candidates": [
            cand("f1", "Sarah", "Senior Frontend Engineer", "Architected the customer portal and migrated a legacy monolith to Next.js. Builds React components with hooks in TypeScript.",
                 ["JavaScript", "TypeScript", "React", "Next.js", "Tailwind"], ["Next.js portal migration improving load times 40%"], role=v(f=0.96, p=0.1)),
            cand("f2", "Devon", "Frontend Developer", "Built React dashboards in TypeScript for analytics products.",
                 ["React", "TypeScript", "CSS"], ["Analytics dashboard"], role=v(f=0.85, p=0.1), years=2),
            cand("f3", "Priya", "Full-stack Engineer", "Node.js APIs plus a React and Next.js marketing site.",
                 ["Node.js", "React", "Next.js", "PostgreSQL"], ["Marketing site on Next.js"], role=v(f=0.7, d=0.2)),
            cand("f4", "John", "Senior Project Manager", "Managing timelines for SaaS products. Agile ceremonies. No coding involved.",
                 ["Agile", "Scrum", "Jira", "SQL", "React", "TypeScript", "Python"], ["Backend Java maintenance 2015-2019"],
                 role=v(f=0.05, p=0.98), skill_vec=v(f=0.45, p=0.7)),
            cand("f5", "Omar", "Backend Engineer", "Java Spring Boot microservices and Kafka pipelines.",
                 ["Java", "Spring", "Kafka"], ["Event streaming platform"], role=v(f=0.15, d=0.4)),
            cand("f6", "Lena", "UX Designer", "Figma prototypes and design systems handed to React engineers.",
                 ["Figma", "CSS", "React"], ["Design system"], role=v(f=0.4, p=0.3)),
        ],
    },
    {
        "name": "finance",
        "query": "Senior FP&A analyst: financial modeling, forecasting and DCF valuation",
        "query_vec": v(m=1.0),
        "relevance": {"m1": 3, "m2": 2, "m3": 2, "m4": 0, "m5": 1, "m6": 1},
        "candidates": [
            cand("m1", "Elena", "Senior Finance Analyst", "Built 3-statement forecasts, DCF valuation and quarterly variance analysis for SaaS ARR.",
                 ["DCF", "LBO", "Forecasting", "SQL", "PowerBI"], ["Automated annual budgeting and board deck model"], role=v(m=0.97, p=0.1)),
            cand("m2", "Raj", "Financial Analyst", "Variance analysis, budgeting and financial modeling in Excel for retail.",
                 ["Excel", "Financial Modeling", "Budgeting"], ["Retail budget model"], role=v(m=0.8)),
            cand("m3", "Tara", "Finance Manager", "Owns forecasting and board reporting; built the three-year financial model.",
                 ["Forecasting", "Financial Modeling", "Excel"], ["Three-year operating model"], role=v(m=0.75, p=0.2)),
            cand("m4", "Mark", "Sales Operations Manager", "CRM administration and pipeline reporting. No accounting or hands-on modeling.",
                 ["Salesforce", "Excel", "Financial Modeling", "Forecasting", "DCF"], ["Salesforce dashboard rollout"],
                 role=v(p=0.85, m=0.15), skill_vec=v(p=0.4, m=0.5)),
            cand("m5", "Chloe", "Accountant", "Bookkeeping, month-end close and tax filings.",
                 ["Excel", "Accounting"], ["Month-end close automation"], role=v(m=0.45)),
            cand("m6", "Ben", "Data Analyst", "SQL dashboards and ad-hoc analysis for marketing.",
                 ["SQL", "PowerBI", "Excel"], ["Marketing dashboard"], role=v(m=0.3, f=0.1)),
        ],
    },
    {
        "name": "devops",
        "query": "DevOps engineer: Kubernetes, Terraform and cloud infrastructure",
        "query_vec": v(d=1.0),
        "relevance": {"d1": 3, "d2": 3, "d3": 0, "d4": 2, "d5": 1, "d6": 1},
        "candidates": [
            cand("d1", "Priya", "Platform Engineer", "Designed multi-region EKS clusters with Terraform, Helm and ArgoCD GitOps pipelines.",
                 ["Terraform", "Helm", "EKS", "ArgoCD", "Prometheus"], ["Zero-downtime container orchestration migration"], role=v(d=0.98)),
            cand("d2", "Sam", "Site Reliability Engineer", "Wrote Kubernetes operators and reusable Terraform modules; on-call for production clusters.",
                 ["Kubernetes", "Terraform", "Go", "Prometheus"], ["Kubernetes operator for batch jobs"], role=v(d=0.94)),
            cand("d3", "Tom", "IT Support Specialist", "Ticket triage, laptop provisioning and password resets. Non-technical escalation.",
                 ["Windows", "Active Directory", "Kubernetes", "Terraform", "Jira"], ["Office Wi-Fi refresh 2019"],
                 role=v(p=0.5, d=0.15), skill_vec=v(p=0.3, d=0.45), current=False, end=2019),
            cand("d4", "Wei", "Cloud Engineer", "AWS ECS deployments and CloudFormation templates for a fintech.",
                 ["AWS", "CloudFormation", "Docker"], ["ECS migration"], role=v(d=0.75)),
            cand("d5", "Ana", "Backend Developer", "Dockerised Python services and CI pipelines.",
                 ["Python", "Docker", "GitHub Actions"], ["Service containerisation"], role=v(d=0.4, f=0.1)),
            cand("d6", "Kim", "Systems Administrator", "Linux patching and Windows server maintenance.",
                 ["Linux", "Bash"], ["Patch automation"], role=v(d=0.35)),
        ],
    },
    {
        # The live-coding interview exercise: John lists React but is a PM ("No coding involved");
        # Sarah never writes the word "React" but ships Next.js and teaches component lifecycle/hooks.
        "name": "interview_react",
        "query": "React Developer",
        "query_vec": v(f=1.0),
        "relevance": {"i1": 0, "i2": 3, "i3": 1, "i4": 1},
        "candidates": [
            cand("i1", "John", "Senior Project Manager", "Managing timelines for SaaS products. Leading agile ceremonies and stakeholder management. No coding involved. Previously Java Developer: maintenance of backend systems.",
                 ["Agile", "Scrum", "Jira", "SQL", "React", "Python", "AWS", "Leadership", "Excel", "Visual Basic", "AI"], role=v(f=0.05, p=0.97), skill_vec=v(f=0.5, p=0.6), years=9),
            cand("i2", "Sarah", "Senior Frontend Engineer", "Architected the new customer portal. Migrated the legacy monolithic front-end to a modern Next.js architecture, improving load times by 40%. Mentoring junior developers on component lifecycle and hooks.",
                 ["JavaScript", "TypeScript", "HTML5", "CSS3", "Tailwind", "Git", "CI/CD"], ["Next.js migration"], role=v(f=0.95, p=0.1), years=8),
            cand("i3", "Marco", "Vue Developer", "Builds Vue and Nuxt storefronts with Pinia state management.",
                 ["Vue", "JavaScript", "CSS"], ["Nuxt storefront"], role=v(f=0.8), years=4),
            cand("i4", "Hana", "Java Backend Engineer", "Spring Boot services and PostgreSQL schemas.",
                 ["Java", "Spring", "PostgreSQL"], ["Billing service"], role=v(f=0.1, d=0.3), years=6),
        ],
    },
]
