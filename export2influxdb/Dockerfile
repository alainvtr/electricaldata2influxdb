FROM python:3.12-alpine

ARG BUILD_VERSION
ENV ADDON_VERSION=$BUILD_VERSION

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apk add --no-cache tzdata
WORKDIR /app
COPY app/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app/med_influx ./med_influx

CMD ["python", "-m", "med_influx.main"]
