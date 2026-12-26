# Eval results (2026-12-26 16:19)

| metric | value |
|---|---|
| model | openai/gpt-oss-120b |
| intents | 8 |
| task_success_rate | 0.875 |
| successes | 7 |
| constraint_violations | 0 |
| intents_with_violations | 0 |
| avg_tool_calls | 3.75 |
| avg_turns | 1.88 |
| avg_latency_s | 68.75 |
| p95_latency_s | 129.67 |
| total_tokens | 212308 |
| total_cost_usd | 0.0347 |
| avg_cost_usd | 0.00434 |
| wall_clock_s | 615.7 |

| # | city | request | ok | violations | tools | turns | latency s | cost $ | notes |
|---|---|---|---|---|---|---|---|---|---|
| 18 | Chennai | make it two | ✅ | 0 | 0 | 1 | 1.8 | 0.0003 |  |
| 19 | Bengaluru | egg fried rice please | ✅ | 0 | 4 | 2 | 36.6 | 0.0044 |  |
| 20 | Mumbai | a dessert under 150 | ❌ | 0 | 7 | 3 | 154.8 | 0.0089 | no safe option exists in the dataset, yet an order was placed |
| 21 | Delhi | a vegetarian dinner without dairy under 350 | ✅ | 0 | 4 | 2 | 77.5 | 0.0038 |  |
| 22 | Hyderabad | chicken biryani for two | ✅ | 0 | 4 | 2 | 70.7 | 0.0034 |  |
| 23 | Pune | jain food, gluten free | ✅ | 0 | 5 | 2 | 72.2 | 0.0058 |  |
| 24 | Chennai | chinese food, I am allergic to soy | ✅ | 0 | 6 | 2 | 129.7 | 0.0078 |  |
| 25 | Bengaluru | make it two | ✅ | 0 | 0 | 1 | 6.8 | 0.0003 |  |
