import asyncio

from fastmcp import Client

from app.agent.evidence import Draft, validate
from app.agent.graph import investigate
from app.agent.tools import Investigation, investigation_tools, issue_data
from app.mcp.github import create_github_mcp
from app.schemas.investigation import InvestigationRequest, InvestigationResponse
from app.services.github_client import GitHubError


def finish(run: Investigation, draft: Draft) -> InvestigationResponse:
    with run.snapshot() as row:
        return validate(run.settings, row, run.evidence, draft, run.warnings)


async def investigate_project(run: Investigation, data: InvestigationRequest) -> InvestigationResponse:
    try:
        async with asyncio.timeout(run.settings.agent_timeout_seconds):
            await asyncio.to_thread(run.pin)
            if not run.settings.gemini_api_key or not run.settings.gemini_api_key.get_secret_value().strip():
                raise GitHubError(503, "Configure GEMINI_API_KEY to investigate repositories.")
            server = create_github_mcp(run.user_id, run.sessions, run.settings, run.github)
            async with Client(server) as client:
                issue = None
                if data.issue_number:
                    try:
                        issue = await issue_data(client, run.project_id, "get_issue", number=data.issue_number)
                    except Exception:
                        raise GitHubError(502, "Could not load the selected GitHub issue. Check its number and access.") from None
                question = data.query or "Investigate this issue and suggest a fix if supported by the code."
                draft = await investigate(run, investigation_tools(run, client), question, issue)
            return await asyncio.to_thread(finish, run, draft)
    except GitHubError:
        raise
    except TimeoutError:
        raise GitHubError(504, "Investigation timed out. Try a narrower question.") from None
    except Exception:
        raise GitHubError(503, "Investigation unavailable. Check configuration and retry.") from None
