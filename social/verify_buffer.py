"""Read-only Buffer connection check: python -m social.verify_buffer. Prints counts and services only."""
import json, sys
from .buffer_client import Buffer, BufferError

if __name__ == '__main__':
    try:
        print(json.dumps(Buffer(max_calls=6).verify(), indent=1))
    except BufferError as e:
        print('Buffer check failed:', e)
        sys.exit(1)
