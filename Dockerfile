FROM python:3.12-slim

RUN useradd --create-home app
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

USER app
ENTRYPOINT ["arbsentinel"]
CMD ["scan"]
