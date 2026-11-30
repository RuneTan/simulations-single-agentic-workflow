"""LangGraph entrypoints for environment and request checks."""
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from nsbi_agent.checkers.contracts import EnvironmentRequest, IntentRequest, ToolResult
from nsbi_agent.checkers.gate1_environment import inspect_environment
from nsbi_agent.checkers.gate2_spec import validate_spec


class CheckState(TypedDict):
    """Carry checker input and output through a single graph invocation."""
    request: dict
    result: dict


def build_check_graph(schema, function):
    """Build a graph whose checker node validates the request against the supplied schema."""
    def check(state):
        result = function(schema.model_validate(state['request']))
        return {'result': result.model_dump(mode='json')}
    graph = StateGraph(CheckState)
    graph.add_node('check', check)
    graph.add_edge(START, 'check')
    graph.add_edge('check', END)
    return graph.compile()


def run_graph(request: EnvironmentRequest):
    """Invoke the environment check through the graph."""
    state = build_check_graph(EnvironmentRequest, inspect_environment).invoke({'request': request.model_dump(exclude_unset=True)})
    return ToolResult.model_validate(state['result'])


def run_spec_graph(request: IntentRequest):
    """Invoke the specification check through the graph."""
    state = build_check_graph(IntentRequest, validate_spec).invoke({'request': request.original()})
    return ToolResult.model_validate(state['result'])
