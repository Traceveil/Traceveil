#!/usr/bin/env bash

set -e

ENV_FILE=".env"

echo "🚀 Setting up environment..."

if [ ! -f "$ENV_FILE" ]; then
    echo "🔐 Generating encryption key..."

    TRACE_ENCRYPTION_KEY=$(uv run python -c \
        "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    )

    cat > "$ENV_FILE" <<EOF
	
IS_DEV=true
TRACE_ENCRYPTION_KEY=$TRACE_ENCRYPTION_KEY
EOF

    echo "✅ Created .env"
else
    echo "✅ .env already exists"
fi

echo "🔥 Starting FastAPI..."

uv run fastapi dev --reload 