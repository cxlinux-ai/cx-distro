# Learn about a Debian package

Start an interactive session with Python 3.10+ and its standard library. Run these commands from the repository root as your usual user.

```sh
python3 tools/package_tutor.py docker
python3 tools/package_tutor.py git --no-save
```

The tutor displays commands as examples. It never installs software or runs generated answers. The built-in lessons cover `docker.io` (also `docker`), `git`, `nginx` and `python3`. For another package, try `python3 tools/package_tutor.py bash`. That path looks up an exact name and description in the local APT cache and teaches the general installation workflow. Check your package lists if the name is unavailable.

## Try the Docker lesson

Press Enter to follow the first unfinished step, or pick a number to revisit any step.

1. **Concepts** covers containers and virtual machines. A VM boots its own guest kernel and may run several applications. Native Linux containers on the same host share a kernel. See [Docker's comparison](https://docs.docker.com/get-started/docker-concepts/the-basics/what-is-a-container/).
2. **Examples** shows how to inspect the candidate version, simulate an install, review changes and verify the client. For example, `apt-get --simulate --no-remove install docker.io` previews a plan. Actual installation can start services. Review it in a disposable environment.
3. **Practice** asks two questions. Try `b`, then `a` in the Docker lesson. Each answer gets feedback. A perfect attempt completes this step. Later attempts keep your best score.
4. **Ask** opens a conversation when a model has been selected. Submit an empty line to return to the menu. Press `q` at the menu to exit.

Reopening the same lesson resumes your progress. SQLite stores the package name, two visited steps, completed attempts and best score under `$XDG_STATE_HOME/cx/tutor/progress.sqlite3` (default `~/.local/state/cx/tutor/progress.sqlite3`). Use `--no-save` for a fresh, in-memory session that neither reads nor changes your saved scores.

## Optional AI explanations and Q&A

Use a trusted local server with a model you already have. For example, these commands assume Ollama with a local `llama3.2:3b` model or a llama.cpp server on port 8080 with the alias `tutor-test`.

```sh
python3 tools/package_tutor.py docker --model llama3.2:3b
python3 tools/package_tutor.py docker --model tutor-test --port 8080 --no-save
```

Select **1** for an AI-guided example or **4** for a conversation. Try asking “What is the difference between Docker containers and virtual machines?” followed by “Show me an example comparing the two in one sentence.”

- The model first selects a built-in explanation, example, practice tip or verification command. Answers labelled `lesson` use that exact course material. When no card matches, the response includes a free-form answer marked `AI`. A model can pick an irrelevant card or generate incorrect advice.
- With `--model`, these actions send the package name, lesson text, current question and up to two previous exchanges to `http://127.0.0.1:11434/v1/chat/completions` by default. Use `--port` to change the port. The tutor never saves the chat. Check your server's own logging and routing policies and keep secrets out of questions.
- Use a server supporting OpenAI-compatible JSON schema responses and a model that can produce a short answer within 256 output tokens. Server errors, incomplete replies and timeouts leave the offline material available. A reachable model can still get facts wrong. Verify any advice before you act on it. AI answers do not affect scores.
- Without `--model` the tutor makes no model requests. It requires no API key.

A useful check for free-form answers is to ask what Dockerfile `COPY` does. Small models may describe only the common case of adding files from your project. Check the [Dockerfile reference](https://docs.docker.com/reference/dockerfile/#copy) for the exact build context and `--from` rules.

## Run the tests

```sh
python3 tests/test_package_tutor.py
# Optional, with coverage.py installed
python3 -m coverage run --branch tests/test_package_tutor.py
python3 -m coverage report --include='*/package_tutor.py' --fail-under=81
```

The automated tests use temporary state and simulated APT and model responses. They do not require a model, root privileges or network access.
