from typing import Annotated

from fastapi import Depends

from api.auth import require_current_user as _require_current_user
from engine.authentication import CurrentUser

require_current_user = Depends(_require_current_user)

# Typed dependency for handlers that need the acting user, which is every
# handler that touches project-scoped data.
CurrentUserDep = Annotated[CurrentUser, Depends(_require_current_user)]
