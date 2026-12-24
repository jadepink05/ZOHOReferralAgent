FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY referral_agent ./referral_agent
COPY run.py .
RUN useradd --create-home agent
USER agent
# Default command; the retry job overrides it with: python run.py retry
CMD ["python", "run.py", "poll"]
