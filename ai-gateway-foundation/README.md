# AI gateway: foundation

Who the personal AI gateway is. Built once and then left alone.

| Made here | Why it must not be rebuilt |
|---|---|
| Resource group `rg-ai-gateway-dev-eastus2` | It holds the two below, and what [`ai-gateway/`](../ai-gateway/README.md) builds |
| Managed identity `id-ai-gateway-dev-eastus2` | Anthropic and OpenAI trust its object ID, which you typed into their consoles. A new identity gets a new one |
| App registration `ai-gateway-dev-eastus2-audience` | The labs check that a token was addressed to it. It has no secret and no permissions |

```shell
cp ai-gateway-foundation/terraform.tfvars.example ai-gateway-foundation/terraform.tfvars    # then fill it in
./stack.sh up ai-gateway-foundation
terraform -chdir=ai-gateway-foundation output
```

You need Owner or Contributor on the subscription, and the right to register apps in Entra ID.

Next: [the console steps](../docs/ai-gateway/CONSOLE-STEPS.md), then `ai-gateway/`.

**Destroying it.** `./stack.sh down` leaves this folder alone. To remove it, name it:
`./stack.sh down ai-gateway-foundation`, after `ai-gateway`. Both labs then refuse the gateway
until you build it again and redo the console steps with the new values.
