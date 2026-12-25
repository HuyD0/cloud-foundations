# The gateway's settings. Committed, so your machine and the pipeline apply the same thing.
# Nothing here is secret. Change it through a pull request.

model_services = {
  gpt_mini = { model = "gpt-5.4-mini", api_types = ["openai/v1/chat/completions", "openai/v1/responses"] }
}
