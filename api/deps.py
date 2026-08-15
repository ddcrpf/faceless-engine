from fastapi import Depends

from api.auth import require_auth as _require_auth

require_auth = Depends(_require_auth)
