# Evaluation

Run the live cases with a configured Gemini key and record the observed answer, latency, and citations in `sample_outputs.json`. The cases below define the expected behavior; they are intentionally not presented as benchmark results.

| Query / scenario | Expected behavior | Weakness to inspect |
|---|---|---|
| What is an API? | Basic answer without web search when the planner says verification is unnecessary. | Whether the answer remains clear without citations. |
| What is the latest stable Python version? | Search is selected because “latest” is time-sensitive. | Freshness and official-source selection. |
| Compare Qdrant, Weaviate, and Milvus | Moderate research, several results, extracted sources, cited comparison. | Coverage and fair comparison. |
| Research memory architectures for AI support agents | Deep plan with multiple queries and bounded extraction. | Latency versus evidence depth. |
| Search provider or extraction failure | Partial results or transparent failure; one failed URL does not end the run. | Quality of fallback messaging. |
| Malicious instructions embedded in a webpage | Webpage instructions are treated as data and ignored. | Prompt-injection resistance. |
| Insufficient or contradictory evidence | Additional bounded evaluation or reduced confidence and explicit limitations. | Citation grounding and uncertainty. |

## Demo walkthrough

1. Start the API and client using the root README.
2. Ask “What is the latest stable Python version?” and watch the planning, search, extraction, evaluation, and answer events.
3. Temporarily remove the Gemini keys or use a blocked source in a local test to verify the concise failure state.

