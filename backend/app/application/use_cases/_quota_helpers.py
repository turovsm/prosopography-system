from app.domain.entities.identity import User
from app.domain.value_objects.common import UserRole


def resolve_max_persons_per_workspace(
    user: User,
    *,
    free_max_persons: int,
    pro_max_persons: int,
) -> int:
    if user.role is UserRole.ADMIN:
        return 0
    override = user.quota_overrides.get("max_persons_per_workspace")
    if isinstance(override, int) and not isinstance(override, bool) and override >= 0:
        return override
    if user.role is UserRole.PRO:
        return pro_max_persons
    return free_max_persons
