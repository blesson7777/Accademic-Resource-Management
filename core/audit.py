from core.models import AuditLog


def log_audit(action, actor=None, obj=None, details='', request=None):
    object_type = ''
    object_id = ''
    if obj is not None:
        object_type = obj.__class__.__name__
        object_id = str(getattr(obj, 'pk', ''))

    ip_address = None
    if request is not None:
        ip_address = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip() or request.META.get('REMOTE_ADDR')

    return AuditLog.objects.create(
        actor=actor,
        action=action,
        object_type=object_type,
        object_id=object_id,
        details=details or '',
        ip_address=ip_address,
    )
