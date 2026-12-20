import json
from collections.abc import Awaitable, Callable
from typing import TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph

from app.agent.evidence import Draft
from app.agent.prompts import FINALIZE, INVESTIGATE
from app.agent.tools import Investigation
from app.core.config import Settings
from app.services.github_client import GitHubError


class State(TypedDict):
    messages: list[BaseMessage]
    iterations: int
    calls: int
    draft: Draft | None


def create_model(settings: Settings) -> ChatGoogleGenerativeAI:
    options = {"thinking_level": "low"} if settings.llm_model.startswith("gemini-3") else {}
    return ChatGoogleGenerativeAI(
        model=settings.llm_model, api_key=settings.gemini_api_key, temperature=settings.llm_temperature,
        timeout=settings.agent_timeout_seconds, max_retries=1, max_output_tokens=4096, **options,
    )


Finalizer = Callable[[list[dict]], Awaitable[Draft]]
Activity = Callable[[str], None]


def build_graph(run: Investigation, tools: dict[str, BaseTool], *,
                finalize_chat: Finalizer | None = None, activity: Activity | None = None):
    settings = run.settings
    model = create_model(settings)
    agent = model.bind_tools(list(tools.values()))
    writer = None if finalize_chat else model.with_structured_output(Draft)
    seen: set[str] = set()

    async def investigate(state: State):
        try:
            reply = await agent.ainvoke(state["messages"])
        except Exception:
            if not run.evidence:
                raise GitHubError(503, "Investigation model unavailable. Check Gemini access and retry.") from None
            run.warnings.append("The model stopped early. Only collected evidence was considered.")
            reply = AIMessage(content="")
        if reply.invalid_tool_calls:
            run.warnings.append("The model requested an invalid tool call.")
        return {"messages": [*state["messages"], reply], "iterations": state["iterations"] + 1}

    def route(state: State):
        reply = state["messages"][-1]
        return "tools" if reply.tool_calls else "finalize"

    async def execute(state: State):
        messages = list(state["messages"])
        calls = state["calls"]
        calls += len(messages[-1].invalid_tool_calls)
        for call in messages[-1].tool_calls:
            if calls >= settings.agent_max_tool_calls:
                break
            calls += 1
            name, args = call["name"], call["args"]
            key = json.dumps([name, args], sort_keys=True)
            if key in seen:
                result = {"error": "Already requested. Try a different approach."}
            else:
                seen.add(key)
                try:
                    if activity and name in tools:
                        activity(name)
                    result = await tools[name].ainvoke(args)
                except GitHubError as exc:
                    if exc.status != 503:
                        raise
                    result = {"error": "Index temporarily unavailable."}
                except Exception:
                    result = {"error": "Tool unavailable or invalid input. Try another approach."}
            if isinstance(result, dict) and "error" in result:
                run.warnings.append("One or more tool requests could not be completed.")
            content = json.dumps(result, ensure_ascii=False)
            if len(content) > 20000:
                run.warnings.append("One tool response exceeded the investigation context limit.")
                content = '{"error":"Too much output. Narrow your request."}'
            messages.append(ToolMessage(content, name=name, tool_call_id=call["id"] or str(calls)))
        return {"messages": messages, "calls": calls}

    def after_tools(state: State):
        if state["iterations"] >= settings.agent_max_iterations or state["calls"] >= settings.agent_max_tool_calls:
            run.warnings.append("Investigation limit reached. The answer may be incomplete.")
            return "finalize"
        return "investigate"

    async def finalize(state: State):
        # Start a clean synthesis request without model scratch text or pending tool calls.
        context = [json.loads(m.content) for m in state["messages"] if isinstance(m, (HumanMessage, ToolMessage))]
        if finalize_chat:
            return {"draft": await finalize_chat(context)}
        try:
            draft = await writer.ainvoke([SystemMessage(FINALIZE), HumanMessage(json.dumps(context, ensure_ascii=False))])
            return {"draft": Draft.model_validate(draft)}
        except Exception:
            raise GitHubError(503, "Gemini could not produce a valid answer. Retry the investigation.") from None

    graph = StateGraph(State)
    graph.add_node("investigate", investigate)
    graph.add_node("tools", execute)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "investigate")
    graph.add_conditional_edges("investigate", route)
    graph.add_conditional_edges("tools", after_tools)
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=False)


async def investigate(run: Investigation, tools: dict[str, BaseTool], question: str, issue: dict | None, *,
                      memory: dict | None = None, finalize_chat: Finalizer | None = None,
                      activity: Activity | None = None) -> Draft:
    budget = (f" You have {run.settings.agent_max_iterations} rounds and "
              f"{run.settings.agent_max_tool_calls - int(issue is not None)} remaining tool calls. "
              f"Read at most {run.settings.agent_max_read_lines} lines per call.")
    inputs = {"query": question, "issue": issue}
    if memory is not None:
        inputs["conversation"] = memory
        budget += " Use conversation for context only. For follow-ups use supplied current evidence when sufficient. " \
                  "Do not repeat searches unnecessarily. Reinvestigate changed code. User reports are not verified facts."
    messages = [SystemMessage(INVESTIGATE + budget), HumanMessage(json.dumps(inputs))]
    graph = build_graph(run, tools, finalize_chat=finalize_chat, activity=activity)
    result = await graph.ainvoke(
        State(messages=messages, iterations=0, calls=int(issue is not None), draft=None),
        config={"recursion_limit": 2 * run.settings.agent_max_iterations + 4},
    )
    return result["draft"]
