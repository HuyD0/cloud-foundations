# Which model answers. Committed, so every change is reviewed and has a date. Nothing here is secret.
# How to change it: docs/MAINTAINING.md, "Changing a model".

models = {
  default = "claude-haiku-5-5"

  # What a person may pick in BotLane's settings, cheapest first. Their choice answers every feature.
  # The default above must be one of the cheapest: services/ai-gateway/tests/test_models_file.py checks.
  choices = [
    "claude-haiku-5-5",
    "openai/gpt-6-luna",
    "google/gemini-3.5-flash-lite",
    "claude-sonnet-5-6",
    "claude-opus-5-6",
  ]

  # A feature that needs another model, by the name the app asks for. The names to pick from are in
  # services/ai-gateway/service/prices.py:
  #   my-app-ask     = "claude-sonnet-5-6"
  #   my-app-capture = "openai/gpt-6-luna"
  #   my-app-plan    = "foundry/gpt-5.4-mini"
  #   my-app-explain = "google/gemini-3.5-flash-lite"
  by_feature = {}
}
