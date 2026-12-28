import json
import re
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from backend.app.core.config import settings

MAX_RESULT_PAGE_SIZE=1000
_STOR