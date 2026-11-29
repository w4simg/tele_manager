FROM python:3.11-slim

# Install system dependencies (ffmpeg is required for yt-dlp to merge video/audio)
RUN apt-get update && apt-get install -y \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy requirements and install them
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the code
COPY . .

# Command to run both bots together in one container
CMD ["python", "run_all.py"]
