from fastapi import Depends

from api.auth import require_auth as _require_auth
from api.auth import require_current_user as _require_current_user

require_auth = Depends(_require_auth)
require_current_user = Depends(_require_current_user)
