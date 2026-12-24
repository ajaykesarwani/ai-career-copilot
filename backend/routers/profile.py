"""
Profile router — resume upload + layout analysis + LinkedIn + GitHub + analysis.

On upload:
  1. Extract text (PyPDF2 → Gemini Vision OCR fallback for scanned PDFs)
  2. Run layout analysis in parallel (Gemini Vision reads visual design)
  3. Parse structured profile fields with ADK / original agent
  4. Return profile with extraction_method + resume_layout for UI transparency

Socials enrichment:
  - GitHub: REST (repos, languages, contributions) + GraphQL (pinned repos)
    + profile README fetch
  - LinkedIn: 3-tier (linkedin-api scraper → public HTML → paste-text),
    all normalised through Gemini LLM structuring
"""

import sys, os, asyncio, logging, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi import APIRouter, UploadFile, File, HTTPException
from models.schemas import (
    CandidateProfile, SocialsRequest, AnalysisRequest,
    AnalysisResponse, ResumeLayout,
)
from agents import (
    ResumeParserAgent, GitHubAgent, LinkedInAgent, ProfileMergerAgent,
    get_adk_resume_parser, get_adk_profile_merger,
    run_profile_pipeline,
)
from utils import extract_text, layout_analyser
from utils import heuristic_parser, llm
from utils.guardrails import screen_text

router = APIRouter()
log = logging.getLogger("profile")

_resume_parser = ResumeParserAgent()
_github_agent  = GitHubAgent()
_linkedin_agent = LinkedInAgent()
_merger_agent  = ProfileMergerAgent()


# Wall-clock budgets (seconds). Each must stay BELOW the frontend's timeout for its endpoint
# (socials 75 s, analyse 100 s) so the user gets a real answer, not a client-side abort.
_GITHUB_BUDGET_S = float(os.getenv("GITHUB_BUDGET_S", "40"))
_LINKEDIN_BUDGET_S = float(os.getenv("LINKEDIN_BUDGET_S", "25"))
_ADK_PARSE_BUDGET_S = float(os.getenv("ADK_PARSE_BUDGET_S", "30"))
_ANALYSE_BUDGET_S = float(os.getenv("ANALYSE_BUDGET_S", "80"))
_LANGGRAPH_CAP_S = float(os.getenv("LANGGRAPH_CAP_S", "35"))
_ADK_CAP_S = float(os.getenv("ADK_CAP_S", "30"))


async def _parse_resume_resilient(raw_text: str) -> tuple[dict, str]:
    """
    Returns ``(parsed_fields, notice)``. Never raises for provider problems: the worst
    case is a regex-only result with a notice telling the user to review the fields.
    """
    notices: list[str] = []
    parsed: dict = {}

    # 1) ADK — only if Gemini is usable right now. After a quota error the breaker is open
    #    and we skip straight to the provider-agnostic parser (no wasted call, no latency).
    if llm.configured("gemini") and not llm.is_open("gemini"):
        try:
            parsed = await asyncio.wait_for(get_adk_resume_parser().parse(raw_text), _ADK_PARSE_BUDGET_S)
            if heuristic_parser.is_empty(parsed):
                raise RuntimeError("ADK parser returned no usable fields")
        except Exception as adk_err:  # noqa: BLE001
            kind = llm.classify_error(adk_err)
            llm.trip("gemini", kind)  # ADK bypasses utils.llm, so tell the breaker ourselves
            log.warning("ADK resume parser failed (%s, %s: %s); falling back", kind,
                        type(adk_err).__name__, str(adk_err)[:200])
            parsed = {}
            notices.append("Gemini quota reached" if kind == "quota" else "Gemini parser unavailable")

    # 2) Shared LLM layer: Gemini → Groq, falling through on errors AND unparseable output.
    if heuristic_parser.is_empty(parsed):
        try:
            parsed = await _resume_parser.parse(raw_text)
            if heuristic_parser.is_empty(parsed):
                raise RuntimeError("model returned no usable fields")
            if notices:
                notices[-1] += " — parsed with the backup model"
        except Exception as e:  # noqa: BLE001
            log.warning("LLM resume parsing failed entirely (%s); using regex extraction only", e)
            parsed = {}
            notices.append("AI parsing is unavailable (all providers failed)")

    # 3) Deterministic pass: contact details are exact strings, so regex fills any gaps.
    parsed, filled = heuristic_parser.fill_gaps(parsed, raw_text)
    if filled:
        log.info("Regex filled fields the model left blank: %s", filled)
    notice = ""
    if any("unavailable (all providers" in n for n in notices):
        notice = ("AI parsing is unavailable right now, so only contact details and skills were read "
                  "automatically. Please review and complete the fields below.")
    elif notices:
        notice = notices[-1] + ". Please review the fields below."
    return parsed, notice


@router.post("/parse", response_model=CandidateProfile)
async def parse_resume(file: UploadFile = File(...)):
    """
    Upload resume → extract text + detect visual layout in parallel.
    Scanned PDFs are automatically OCR'd via Gemini Vision.
    Layout analysis (columns, accent colour, section order) runs simultaneously
    so the generated documents can reproduce the user's own style.
    """
    max_mb = int(os.getenv("MAX_UPLOAD_MB", 10))
    content = await file.read()
    if len(content) > max_mb * 1024 * 1024:
        raise HTTPException(413, f"File too large — max {max_mb}MB")

    fname = file.filename or "resume.pdf"

    # Run text extraction and layout analysis in parallel
    extraction_task = asyncio.to_thread(extract_text, content, fname)
    layout_task     = layout_analyser.analyse_layout(content, fname)
    extraction, layout_raw = await asyncio.gather(extraction_task, layout_task)

    raw_text = extraction["text"]
    method   = extraction["method"]

    if not raw_text.strip():
        raise HTTPException(
            422,
            "Could not extract text from this file even after OCR. "
            "Try a text-based PDF, a DOCX, or paste as .txt."
        )

    guard = screen_text(raw_text, source="resume_upload")
    if not guard.safe:
        raw_text = "[Content flagged as potentially unsafe and excluded from parsing.]"

    # Parse structured fields. Order: ADK (Gemini) → shared LLM layer (Gemini→Groq) →
    # deterministic regex. Each step is tried on *any* failure or empty result, and the
    # regex pass always fills contact fields the model left blank.
    parsed, notice = await _parse_resume_resilient(raw_text)

    contact = [parsed.get(k) for k in ("email", "phone", "location", "linkedin_url", "github_url")]
    log.info("Resume parsed: method=%s chars=%d name=%r contact_fields_found=%d/5 notice=%r",
             method, len(raw_text), parsed.get("name", ""), sum(bool(c) for c in contact), notice)

    # --- NORMALIZE ADK OUTPUT TO MATCH CandidateProfile SCHEMA ---

    # top_projects: list[str]
    projects = parsed.get("top_projects") or []
    normalized_projects: list[str] = []
    for p in projects:
        if isinstance(p, str):
            normalized_projects.append(p)
        elif isinstance(p, dict):
            title = (p.get("title") or "").strip()
            desc = (p.get("description") or "").strip()
            combined = f"{title} — {desc}" if title and desc else title or desc
            if combined:
                normalized_projects.append(combined)
    parsed["top_projects"] = normalized_projects

    # education: str
    education = parsed.get("education")
    if isinstance(education, list):
        parts: list[str] = []
        for e in education:
            if isinstance(e, dict):
                inst  = (e.get("institution") or "").strip()
                degree = (e.get("degree") or "").strip()
                years  = (e.get("years") or e.get("dates") or "").strip()
                line = ", ".join(x for x in [degree, inst, years] if x)
                if line:
                    parts.append(line)
            elif isinstance(e, str):
                if e.strip():
                    parts.append(e.strip())
        parsed["education"] = " | ".join(parts)
    elif not isinstance(education, str):
        parsed["education"] = ""

    layout_obj = ResumeLayout(**layout_raw) if layout_raw else ResumeLayout()

    return CandidateProfile(
        raw_resume=raw_text[:4000],
        extraction_method=method,
        resume_layout=layout_obj,
        parse_notice=notice,
        **parsed,
    )


@router.post("/socials", response_model=CandidateProfile)
async def enrich_socials(req: SocialsRequest):
    """
    Enrich profile with GitHub (deep: pinned repos, README, contributions)
    and LinkedIn (3-tier: linkedin-api → public HTML → pasted text).
    Both calls run concurrently.
    """
    profile = req.current_profile.model_dump()

    # Screen inputs
    if req.linkedin_text:
        guard = screen_text(req.linkedin_text, source="linkedin_text")
        if not guard.safe:
            req = req.model_copy(update={"linkedin_text": ""})
    if req.bio:
        guard = screen_text(req.bio, source="bio")
        if not guard.safe:
            req = req.model_copy(update={"bio": ""})

    # Run GitHub and LinkedIn enrichment concurrently
    gh_task = (
        _github_agent.enrich(req.github_url)
        if req.github_url else asyncio.sleep(0, result={})
    )
    li_task = (
        _linkedin_agent.enrich(
            linkedin_url=req.current_profile.linkedin_url or "",
            linkedin_text=req.linkedin_text or ""
        )
        if (req.current_profile.linkedin_url or req.linkedin_text) else asyncio.sleep(0, result={})
    )

    # Independent budgets: a slow LinkedIn fetch must not eat GitHub's time, and vice versa.
    gh_data, li_data = await asyncio.gather(
        asyncio.wait_for(gh_task, _GITHUB_BUDGET_S),
        asyncio.wait_for(li_task, _LINKEDIN_BUDGET_S),
        return_exceptions=True,
    )

    notices: list[str] = []
    for label, result in (("GitHub", gh_data), ("LinkedIn", li_data)):
        if isinstance(result, asyncio.TimeoutError):
            notices.append(f"{label} enrichment timed out")
            log.warning("%s enrichment exceeded its time budget", label)
        elif isinstance(result, BaseException):
            notices.append(f"{label} enrichment failed")
            log.warning("%s enrichment failed: %s: %s", label, type(result).__name__, result)
    if notices:
        profile["enrichment_notice"] = "; ".join(notices) + " — your profile is unchanged. You can continue or retry."

    if isinstance(gh_data, dict):
        profile.update(gh_data)
    if req.github_url:
        profile["github_url"] = req.github_url

    if isinstance(li_data, dict):
        li_structured = li_data.get("linkedin_structured", {})
        if li_structured:
            profile["linkedin_structured"] = li_structured
        # Backfill top-level fields only if not already set from resume parse
        if not profile.get("education") and li_data.get("linkedin_education"):
            profile["education"] = li_data["linkedin_education"]
        if not profile.get("location") and li_data.get("linkedin_location"):
            profile["location"] = li_data["linkedin_location"]
        # Merge LinkedIn skills with existing skills (deduplicated)
        li_skills = li_data.get("linkedin_skills", [])
        if li_skills:
            existing = set(s.lower() for s in profile.get("skills", []))
            new_skills = [s for s in li_skills if s.lower() not in existing]
            profile["skills"] = profile.get("skills", []) + new_skills[:10]
        # Use LinkedIn summary to enrich bio if user didn't provide one
        if not profile.get("bio") and li_data.get("linkedin_summary"):
            profile["bio"] = li_data["linkedin_summary"]

    if req.linkedin_text:
        profile["linkedin_text"] = req.linkedin_text[:3000]
    if req.bio:
        profile["bio"] = req.bio

    return CandidateProfile(**profile)


async def _run_analysis(profile_dict: dict, prefs_dict: dict) -> dict:
    """
    Produce the analysis within ``_ANALYSE_BUDGET_S`` seconds or fail with a clear 503.

    Previously this ran up to three complete pipelines back-to-back (LangGraph, then ADK, then
    the direct merger). The LangGraph path *re-parsed the résumé and re-fetched GitHub* even
    though both had been done in earlier steps, and its merge node swallowed errors and returned
    score 0, which silently triggered the next full attempt — up to ~7 sequential LLM calls.
    Now: reuse what was already extracted, try the cheapest healthy path first, give each attempt
    a slice of one overall deadline, and skip Gemini-only paths while Gemini is known-unhealthy.
    """
    deadline = time.monotonic() + _ANALYSE_BUDGET_S

    def left(cap: float) -> float:
        return max(1.0, min(cap, deadline - time.monotonic()))

    gemini_healthy = lambda: llm.configured("gemini") and not llm.is_open("gemini")  # noqa: E731
    already_parsed = bool(profile_dict.get("skills") or profile_dict.get("title"))

    attempts: list[tuple[str, float, object]] = []
    if not already_parsed and gemini_healthy():
        # Nothing extracted yet: the LangGraph pipeline (parse → enrich → merge) does the whole job.
        attempts.append(("langgraph", _LANGGRAPH_CAP_S, lambda: _analyse_langgraph(profile_dict, prefs_dict)))
    if gemini_healthy():
        attempts.append(("adk", _ADK_CAP_S, lambda: get_adk_profile_merger().merge_and_analyse(profile_dict, prefs_dict)))
    # Provider-agnostic path (Gemini → Groq): always last, gets whatever time remains.
    attempts.append(("direct", float("inf"), lambda: _merger_agent.merge_and_analyse(profile_dict, prefs_dict)))

    errors: list[str] = []
    for name, cap, run in attempts:
        if name == "adk" and not gemini_healthy():
            continue  # Gemini was paused by an earlier failure in this very request
        try:
            result = await asyncio.wait_for(run(), left(cap))
            if result and result.get("strength_score", 0) > 0:
                log.info("analysis produced by %s path", name)
                return result
            errors.append(f"{name}: empty result")
        except Exception as e:  # noqa: BLE001
            kind = llm.classify_error(e)
            if name != "direct":
                llm.trip("gemini", kind)  # these paths are Gemini-bound; tell the breaker
            errors.append(f"{name}: {kind} ({type(e).__name__})")
            log.warning("analysis path %s failed (%s): %s", name, kind, e)

    raise HTTPException(
        503,
        "The AI analysis could not be completed in time (" + "; ".join(errors) + "). "
        "Your profile is saved — please try again in a minute.",
    )


async def _analyse_langgraph(profile_dict: dict, prefs_dict: dict) -> dict:
    pr = await run_profile_pipeline(
        raw_resume=profile_dict.get("raw_resume", ""),
        preferences=prefs_dict,
        github_url=profile_dict.get("github_url", ""),
        linkedin_text=profile_dict.get("linkedin_text", ""),
        bio=profile_dict.get("bio", ""),
    )
    return {"analysis": pr["analysis"], "strength_score": pr["strength_score"],
            "suggested_skills": pr["suggested_skills"], "best_fit_roles": pr["best_fit_roles"]}


@router.post("/analyse", response_model=AnalysisResponse)
async def analyse_profile(req: AnalysisRequest):
    """
    Run full analysis pipeline.
    Path 1: LangGraph typed state graph (parse → enrich → merge)
    Path 2: ADK ProfileMerger (LlmAgent + google_search tool)
    Path 3: Original ProfileMerger (direct Gemini)
    """
    profile_dict = req.profile.model_dump()
    prefs_dict   = req.preferences.model_dump()
    result = await _run_analysis(profile_dict, prefs_dict)

    updated = CandidateProfile(**{**profile_dict, **result, "strength_score": result["strength_score"]})
    return AnalysisResponse(
        analysis=result["analysis"],
        strength_score=result["strength_score"],
        suggested_skills=result.get("suggested_skills", []),
        best_fit_roles=result.get("best_fit_roles", []),
        updated_profile=updated,
    )
