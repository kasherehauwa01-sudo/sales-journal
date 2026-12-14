"""Shared code/article search; separators never become part of an identifier."""
import re
from sqlalchemy import or_, true
from app.models import SaleItem


def identifier_tokens(value):
    return list(dict.fromkeys(token.lower() for token in re.split(r'[\s,]+', value or '') if token))


def identifier_condition(value):
    tokens = identifier_tokens(value)
    if not tokens:
        return true()
    return or_(*(column.icontains(token, autoescape=True)
                 for token in tokens for column in (SaleItem.code, SaleItem.article)))


def product_search_condition(value):
    # Keep phrase searches by name while also accepting identifier lists.
    return or_(identifier_condition(value), SaleItem.name.icontains(value.strip(), autoescape=True))
