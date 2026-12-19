# codex-deepseek-duo

Switch between GPT, direct DeepSeek and Alibaba Token Plan in the same Codex CLI chat. Open `/model` and choose the model for your next turn. The routes never fall back to another billing account.

Set `DEEPSEEK_API_KEY`, `ALIBABA_TOKEN_PLAN_API_KEY`, or both in `~/.config/duo/env` (mode 600). Use the Singapore Token Plan credential, not a pay-as-you-go key. The launcher also accepts either key in the environment. Rebuild the picker after changing which accounts are configured.

All `qwen-` entries use Alibaba: `qwen-4-max`, `qwen-3.8-max`, `qwen-3.8-flash`, `qwen-3.7-max`, `qwen-3.7-plus`, `qwen-3.6-flash`, `qwen-deepseek-flash` and `qwen-deepseek-v4-pro`. The last two target DeepSeek V4.1 Flash 1214 and V4 Pro 0813. Codex reserves 10% of each plan model's 1,000,000-token window, leaving 900,000 usable tokens. Plan entries are text-only without standalone search. Unprefixed DeepSeek entries still bill DeepSeek directly.

Only `qwen-deepseek-flash` and `qwen-deepseek-v4-pro` start automatic compaction at 700,000 tokens. This doesn't reduce their usable window. Leave `model_auto_compact_token_limit` unset in Codex if you want to use the catalog's per-model thresholds.

```text
Select Model and Effort

  1. GPT-6.3-Astra
  2. DeepSeek-Flash
  3. DeepSeek-V4-Pro
  4. GPT-6.2-Astra
  ...
```

The GPT choices depend on your account. GPT uses your existing ChatGPT login. DeepSeek bills your [DeepSeek API account](https://platform.deepseek.com/api_keys) separately.

**Switching providers shares chat context.** The selected provider can receive earlier messages, project instructions, files included in context and tool results. Start a new chat to keep unrelated work separate. Use only material you can share with that provider.

## Try it in one session

You'll need Python 3.14 or newer with `compression.zstd`, `cryptography` for encrypted summaries (installed by uv), and [Codex CLI](https://developers.openai.com/codex/cli/) signed in with ChatGPT. Back up `$CODEX_HOME/codex-deepseek-duo/summary.key` privately after first compaction. Keep using Duo to resume compacted chats.

```sh
git clone https://github.com/SnakeO/codex-deepseek-duo.git
cd codex-deepseek-duo
mkdir -p ~/.local/bin
ln -s "$PWD/codex-duo" ~/.local/bin/codex-duo
```

Put `~/.local/bin` on your PATH or run `./codex-duo` from the checkout. If your system Python is older, [uv](https://docs.astral.sh/uv/) can install the command and Python together instead of the symlink.

```sh
uv tool install --python 3.14 git+https://github.com/SnakeO/codex-deepseek-duo.git
```

Duo reads `DEEPSEEK_API_KEY` from the environment first, then from `~/.config/duo/env`. If you already use [claude-deepseek-duo](https://github.com/SnakeO/claude-deepseek-duo), you can reuse its key file. Set `DUO_ENV_FILE` to use another key file for a single session.

To create the file, run the following and enter `DEEPSEEK_API_KEY=your-key` in the editor. Keep the file private.

```sh
mkdir -p ~/.config/duo
(umask 077 && touch ~/.config/duo/env)
chmod 600 ~/.config/duo/env
nano ~/.config/duo/env
```

From a project directory, try any of these commands.

```sh
codex-duo
codex-duo -m deepseek-flash
codex-duo -m deepseek-v4-pro
codex-duo exec -m deepseek-flash "Summarize the changes in this checkout"
```

Use `/model` inside the chat. At the reasoning picker press **s** for this session only. **Enter** saves the default in Codex, which can affect plain `codex` after Duo exits. If that happens, run `codex-duo` and set a GPT model as the default.

The launcher starts a loopback router, creates a temporary profile and removes it on normal exit. It leaves your base routing settings alone. This mode uses its own process. Close the chat in other clients before running `codex-duo resume`. For shared daemon sessions on macOS, use the optional setup below.

## Optional macOS integration for plain `codex`

This installs a per-user launch agent and changes `openai_base_url` and `model_catalog_json` in the Codex user config. These settings affect other clients sharing that config. The installer backs up the original config privately and stops if it finds an existing provider override or custom catalog. Keep the installed package or checkout in place.

Use the default key file for this mode. The background service runs independently of your shell. Close any active Duo launcher before installing.

```sh
codex-duo --install-macos
codex
```

Open `/model`. If the daemon still lists only GPT, run the following from the checkout. It reselects the current OpenAI provider through Codex's local app server to refresh its catalog. It can add `model_provider = "openai"` to the config.

```sh
uv run tools/refresh_picker.py
```

Alternatively, finish your active sessions and run `codex app-server daemon restart`. Then resume your chat. The local URL warning in the picker is expected. Keep screenshots of that URL private.

To uninstall, close clients using Duo, then run the following before removing the package or checkout.

```sh
codex-duo --uninstall-macos
```

Reopen Codex after removal. The original backup remains in `~/.codex/codex-deepseek-duo/` (or under `CODEX_HOME`). It may contain sensitive settings.

## How routing works

- The router listens only on `127.0.0.1`. It uses a random local path and rejects browser origins. It streams responses over HTTP and keeps no request log.
- GPT requests use Codex's ChatGPT authentication. The router creates fresh DeepSeek headers with the DeepSeek key, dropping OpenAI authentication, cookies and account metadata.
- Duo builds the model list locally from Codex's cache or bundled catalog. The DeepSeek model IDs are `deepseek-flash` and `deepseek-v4-pro`. Flash accepts images. Pro is text-only. Both use standard function tools.
- The router filters incompatible reasoning records when switching models. It blocks exact matches to long non-URL values from the key file in requests to DeepSeek. This limited check cannot catch every secret.
- On compaction, the selected provider generates the summary. Duo encrypts it locally and restores it when switching. The optional picker refresh script uses `websockets` through uv.

## Limits and tests

This project targets local Codex CLI sessions signed in with ChatGPT. OpenAI API-key login, cloud sessions, custom providers, other profiles and remote DeepSeek compaction are unsupported. Very long chats may need a fresh session. Availability of tools varies by model. The macOS install takes a snapshot of the GPT list. Reinstall to rebuild it after catalog changes.

Run the offline tests from the repository root. They use synthetic inputs and a mocked upstream.

```sh
python3 -m unittest discover -s tests -v
```

See [DeepSeek's Codex guide](https://api-docs.deepseek.com/quick_start/agent_integrations/codex/) and [Codex configuration](https://developers.openai.com/codex/config-advanced/) for provider details.

Independent project. [MIT license](LICENSE).
