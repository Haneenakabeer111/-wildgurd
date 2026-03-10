from django import template

register = template.Library()

def _role(user):
    profile = getattr(user, "profile", None)
    return (getattr(profile, "role", "") or "").strip().lower()

@register.filter(name='is_officer')
def is_officer(user):
    return _role(user) == 'officer'

@register.filter(name='is_office')
def is_office(user):
    return _role(user) == 'office'

@register.filter(name='is_farmer')
def is_farmer(user):
    return _role(user) == 'farmer'

@register.filter(name='is_resident')
def is_resident(user):
    return _role(user) in {'resident', 'local resident'}
