variable "drill_speech" {
  description = "Read replies for one iPhone app. Omit to disable. The limit is shared across 33 UTC dates."
  type = object({
    app                    = string
    limit                  = optional(number, 900000)
    openai_voice_month_usd = optional(number, 0)
  })
  default = null

  validation {
    condition = var.drill_speech == null ? true : (
      var.drill_speech.openai_voice_month_usd >= 0 &&
      var.drill_speech.openai_voice_month_usd <= 2000 &&
      floor(var.drill_speech.openai_voice_month_usd) == var.drill_speech.openai_voice_month_usd
    )
    error_message = "The optional OpenAI voice budget must be whole US dollars from 0 (off) to 2000."
  }

  validation {
    condition     = var.drill_speech == null ? true : try(contains(var.apps[var.drill_speech.app].models, "daily-drill-coach"), false)
    error_message = "Speech needs a registered app with the daily-drill-coach feature."
  }
  validation {
    condition     = var.drill_speech == null ? true : try(var.drill_speech.limit >= 1 && var.drill_speech.limit <= 900000 && floor(var.drill_speech.limit) == var.drill_speech.limit, false)
    error_message = "The shared speech allowance must be a whole number of bytes between 1 and 900000."
  }
}

locals {
  speech_account = try(data.terraform_remote_state.gcp[0].outputs.speech_account, null)
  speech_env = var.drill_speech == null ? {} : merge({
    DRILL_SPEECH_APP      = var.drill_speech.app
    DRILL_SPEECH_LIMIT    = tostring(var.drill_speech.limit)
    DRILL_SPEECH_PROJECT  = local.google.project_id
    DRILL_SPEECH_ACCOUNT  = local.speech_account
    DRILL_SPEECH_PROVIDER = "//iam.googleapis.com/${local.google.provider}"
    DRILL_SPEECH_AUDIENCE = trimsuffix(local.google.token_scope, "/.default")
    }, var.drill_speech.openai_voice_month_usd == 0 ? {} : {
    DRILL_OPENAI_VOICE_MONTH_USD = tostring(var.drill_speech.openai_voice_month_usd)
  })
}
