from __future__ import annotations

import typing as t

from sqlglot import exp, generator, parser, tokens, transforms
from sqlglot.dialects.dialect import Dialect, no_ilike_sql, rename_func, trim_sql
from sqlglot.helper import csv, seq_get
from sqlglot.tokens import TokenType

PASSING_TABLE_ALIAS_TOKENS = parser.Parser.TABLE_ALIAS_TOKENS - {
    TokenType.COLUMN,
    TokenType.RETURNING,
}


def _limit_sql(self, expression):
    return self.fetch_sql(exp.Fetch(direction="FIRST", count=expression.expression))


def _parse_xml_table(self) -> exp.XMLTable:
    this = self._parse_string()

    passing = None
    columns = None

    if self._match_text_seq("PASSING"):
        # The BY VALUE keywords are optional and are provided for semantic clarity
        self._match_text_seq("BY", "VALUE")
        passing = self._parse_csv(
            lambda: self._parse_table(alias_tokens=PASSING_TABLE_ALIAS_TOKENS)
        )

    by_ref = self._match_text_seq("RETURNING", "SEQUENCE", "BY", "REF")

    if self._match_text_seq("COLUMNS"):
        columns = self._parse_csv(lambda: self._parse_column_def(self._parse_field(any_token=True)))

    return self.expression(
        exp.XMLTable,
        this=this,
        passing=passing,
        columns=columns,
        by_ref=by_ref,
    )


class Oracle(Dialect):
    time_mapping = {'AM': '%p', 'A.M.': '%p', 'PM': '%p', 'P.M.': '%p', 'D':
        '%u', 'DAY': '%A', 'DD': '%d', 'DDD': '%j', 'DY': '%a', 'HH': '%I',
        'HH12': '%I', 'HH24': '%H', 'IW': '%V', 'MI': '%M', 'MM': '%m',
        'MON': '%b', 'MONTH': '%B', 'SS': '%S', 'WW': '%W', 'YY': '%y',
        'YYYY': '%Y'}


    class Parser(parser.Parser):
        FUNCTIONS = {**parser.Parser.FUNCTIONS, 'DECODE': exp.Matches.
            from_arg_list, 'SQUARE': lambda args: exp.Pow(this=seq_get(args,
            0), expression=exp.Literal.number(2))}
        FUNCTION_PARSERS: t.Dict[str, t.Callable] = {**parser.Parser.
            FUNCTION_PARSERS, 'XMLTABLE': _parse_xml_table}

        def _parse_column(self) -> t.Optional[exp.Expression]:
            """Parse a column expression which could be a column reference or a function call"""
            if self._match(TokenType.STAR):
                return exp.Star()
            
            identifier = self._parse_id_var()
            if not identifier:
                return None
                
            if self._match(TokenType.L_PAREN):
                return self._parse_function(identifier)
                
            return exp.Column(this=identifier)


    class Generator(generator.Generator):
        LOCKING_READS_SUPPORTED = True
        TYPE_MAPPING = {**generator.Generator.TYPE_MAPPING, exp.DataType.
            Type.TINYINT: 'NUMBER', exp.DataType.Type.SMALLINT: 'NUMBER',
            exp.DataType.Type.INT: 'NUMBER', exp.DataType.Type.BIGINT:
            'NUMBER', exp.DataType.Type.DECIMAL: 'NUMBER', exp.DataType.
            Type.DOUBLE: 'DOUBLE PRECISION', exp.DataType.Type.VARCHAR:
            'VARCHAR2', exp.DataType.Type.NVARCHAR: 'NVARCHAR2', exp.
            DataType.Type.TEXT: 'CLOB', exp.DataType.Type.BINARY: 'BLOB',
            exp.DataType.Type.VARBINARY: 'BLOB'}
        TRANSFORMS = {**generator.Generator.TRANSFORMS, **transforms.
            UNALIAS_GROUP, exp.ILike: no_ilike_sql, exp.Limit: _limit_sql,
            exp.Trim: trim_sql, exp.Matches: rename_func('DECODE'), exp.
            StrToTime: lambda self, e:
            f"TO_TIMESTAMP({self.sql(e, 'this')}, {self.format_time(e)})",
            exp.Subquery: lambda self, e: self.subquery_sql(e, sep=' '),
            exp.Table: lambda self, e: self.table_sql(e, sep=' '), exp.
            TimeToStr: lambda self, e:
            f"TO_CHAR({self.sql(e, 'this')}, {self.format_time(e)})", exp.
            UnixToTime: lambda self, e:
            f"TO_DATE('1970-01-01','YYYY-MM-DD') + ({self.sql(e, 'this')} / 86400)"
            , exp.Substring: rename_func('SUBSTR'), exp.ToChar: lambda self,
            e: self.function_fallback_sql(e)}

        def query_modifiers(self, expression: exp.Expression, *sqls: str) -> str:
            """Append query modifiers like WITH, ORDER BY, etc."""
            sql = self.sep().join(sqls)
            
            if expression.args.get("with"):
                sql = f"{self.with_sql(expression.args['with'])}{sql}"
                
            if expression.args.get("laterals"):
                sql = f"{sql}{self.sep()}{self.expressions(expression.args['laterals'])}"
                
            if expression.args.get("joins"):
                sql = f"{sql}{self.sep()}{self.expressions(expression.args['joins'])}"
                
            if expression.args.get("where"):
                sql = f"{sql}{self.sep()}{self.where_sql(expression.args['where'])}"
                
            if expression.args.get("group"):
                sql = f"{sql}{self.sep()}{self.group_sql(expression.args['group'])}"
                
            if expression.args.get("having"):
                sql = f"{sql}{self.sep()}{self.having_sql(expression.args['having'])}"
                
            if expression.args.get("order"):
                sql = f"{sql}{self.sep()}{self.order_sql(expression.args['order'])}"
                
            if expression.args.get("limit"):
                sql = f"{sql}{self.sep()}{self.limit_sql(expression.args['limit'])}"
                
            if expression.args.get("offset"):
                sql = f"{sql}{self.sep()}{self.offset_sql(expression.args['offset'])}"
                
            return sql

        def offset_sql(self, expression: exp.Offset) -> str:
            """Generate SQL for OFFSET clause"""
            return f"OFFSET {self.sql(expression, 'this')} ROWS"

        def column_sql(self, expression: exp.Column) -> str:
            """Generate SQL for column references"""
            return self.sql(expression, 'this')

        def xmltable_sql(self, expression: exp.XMLTable) -> str:
            """Generate SQL for XMLTABLE expressions"""
            this = self.sql(expression, 'this')
            passing = self.expressions(expression, key='passing', flat=True)
            columns = self.expressions(expression, key='columns', flat=True)
            
            sql = f"XMLTABLE({this}"
            
            if passing:
                sql += f" PASSING {passing}"
                
            if expression.args.get('by_ref'):
                sql += " RETURNING SEQUENCE BY REF"
                
            if columns:
                sql += f" COLUMNS {columns}"
                
            return f"{sql})"


    class Tokenizer(tokens.Tokenizer):
        KEYWORDS = {**tokens.Tokenizer.KEYWORDS, '(+)': TokenType.
            JOIN_MARKER, 'COLUMNS': TokenType.COLUMN, 'MATCH_RECOGNIZE':
            TokenType.MATCH_RECOGNIZE, 'MINUS': TokenType.EXCEPT,
            'NVARCHAR2': TokenType.NVARCHAR, 'RETURNING': TokenType.
            RETURNING, 'START': TokenType.BEGIN, 'TOP': TokenType.TOP,
            'VARCHAR2': TokenType.VARCHAR}
