FROM python:3.12-bookworm
RUN git --version && pip install --no-cache-dir "openai>=1.40" "anthropic>=0.40" "rich>=13" "prompt_toolkit>=3.0"
WORKDIR /opt/base
COPY sevolo sevolo
COPY tests tests
COPY AGENTS.md README.md pyproject.toml rescue.py .gitignore ./
COPY eval/self_evolution/experiment.py /opt/experiment.py
ENV HOME=/tmp/home PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 NO_COLOR=1
USER 10001:10001
ENTRYPOINT ["python", "-I", "-u", "/opt/experiment.py"]
