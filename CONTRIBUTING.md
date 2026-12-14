# Contributing to Hikaro Interview Simulator

Thanks for your interest! Bug reports, ideas and pull requests are welcome.

## Getting set up

```bat
git clone https://github.com/YOUR_GITHUB_USERNAME/hikaro-interview-simulator.git
cd hikaro-interview-simulator
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
```

Copy `.env.example` to `.env` and `listener_server/.env.example` to `listener_server/.env`. API keys go in
`listener_server/.env` only. The test suite needs no keys.

## Running the tests

```bat
.venv\Scripts\python -m unittest discover -s tests -t .
```

On Linux / macOS set `QT_QPA_PLATFORM=offscreen`. AI providers and Windows devices are mocked, so tests run anywhere.

## Making a change

1. Open an issue first for anything larger than a small fix.
2. Create a branch: `git checkout -b feature/short-name`.
3. Keep changes focused; add or update tests for the behaviour you change.
4. Run the tests and `python -m pyflakes <changed files>`.
5. Open a pull request using the template.

## Guidelines

- **Never commit secrets** - `.env` files, keys, session logs or recordings.
- **Keep the practice framing** - the panel stays visible and labelled PRACTICE SESSION; no features that hide it
  from screen sharing or control the keyboard / mouse.
- Provider keys stay on the server; the desktop app only talks to the server.
- Answers shown to students stay short (2-5 spoken lines).

By contributing you agree that your contributions are licensed under the MIT License and that you follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
