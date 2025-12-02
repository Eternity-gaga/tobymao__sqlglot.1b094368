from sqlglot import exp


def expand_multi_table_selects(expression):
    """
    Replace multiple FROM expressions with JOINs.

    Example:
        >>> from sqlglot import parse_one
        >>> expand_multi_table_selects(parse_one("SELECT * FROM x, y")).sql()
        'SELECT * FROM x CROSS JOIN y'
    """

    return expression
