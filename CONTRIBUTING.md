# Contributing to Vonage Voice Bot

Thank you for your interest in contributing to **Vonage Voice Bot**! We welcome contributions, bug reports, feature requests, and improvements from the community.

---

## Code of Conduct

By participating in this project, you agree to abide by our [Code of Conduct](CODE_OF_CONDUCT.md). Please read it to ensure a welcoming and inclusive environment for everyone.

---

## How to Contribute

### 1. Reporting Bugs & Requesting Features

- Search existing issues to verify your bug or request hasn't already been submitted.
- Open a new issue using our structured issue templates:
  - [Bug Report](.github/ISSUE_TEMPLATE/bug_report.yml)
  - [Feature Request](.github/ISSUE_TEMPLATE/feature_request.yml)
- Provide clear steps to reproduce, expected vs. actual behavior, and relevant logs (redacting API keys or credentials).

### 2. Setting Up Your Local Environment

1. **Clone the repository:**
   ```bash
   git clone https://github.com/your-org/vonage-voice-bot.git
   cd vonage-voice-bot
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

4. **Copy `.env.example` to `.env`:**
   ```bash
   cp .env.example .env
   ```

---

## Development Workflow & Testing

Before submitting a Pull Request, verify that all existing tests pass and your code compiles cleanly.

### Running Tests

Run the full test suite using `pytest`:

```bash
make test
# Or directly:
.venv/bin/python -m pytest
```

### Compilation & Syntax Checks

Check for Python compilation errors across the codebase:

```bash
make check
```

### Validating Docker Compose Setup

```bash
make config
```

---

## Submitting Pull Requests

1. **Fork the repo** and create a descriptive branch:
   ```bash
   git checkout -b feature/my-new-feature
   ```
2. **Commit your changes** with clear, concise commit messages.
3. **Ensure tests pass** and add new unit tests for any new features or bug fixes.
4. **Push to your fork** and submit a Pull Request against the `main` branch using our [PR Template](.github/PULL_REQUEST_TEMPLATE.md).

---

## Coding Guidelines

- **Python Style**: Follow PEP 8 style conventions. Keep functions modular and clearly typed where possible.
- **Async Safety**: Avoid blocking IO calls within main asyncio event loops.
- **Credentials & Security**: Never commit `.env` files, API keys, JWT private keys (`*.key`, `*.pem`), or live phone credentials. Use environment variables for configuration.
- **Documentation**: Update [README.md](README.md) or docstrings if your changes modify environment variables, endpoints, or features.

Thank you for contributing!
