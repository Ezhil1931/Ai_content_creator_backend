from langchain_core.exceptions import OutputParserException
from langchain_core.runnables import RunnableLambda


class InvalidAgentResponse(RuntimeError):
    pass


def structured_chain(prompt, llm, parser, stage):
    """Constrain generation at the provider and validate before advancing the graph."""
    schema = parser.pydantic_object
    model = llm.bind(
        chat_template_kwargs={"enable_thinking": False},
        response_format={"type": "json_schema", "json_schema": {
            "name": schema.__name__, "schema": schema.model_json_schema(),
        }},
    )
    chain = (prompt | model | parser).with_retry(
        retry_if_exception_type=(OutputParserException,), stop_after_attempt=2,
    )

    async def invoke(data):
        try:
            return await chain.ainvoke(data)
        except OutputParserException as exc:
            raise InvalidAgentResponse(
                f"The AI returned an incomplete response twice during {stage}. Please start a new run."
            ) from exc

    return RunnableLambda(invoke)
