import ast
import collections
import itertools
import math

from sqlglot import exp, generator, planner, tokens
from sqlglot.dialects.dialect import Dialect, inline_array_sql
from sqlglot.errors import ExecuteError
from sqlglot.executor.context import Context
from sqlglot.executor.env import ENV
from sqlglot.executor.table import RowReader, Table
from sqlglot.helper import csv_reader, subclasses


class PythonExecutor:

    def __init__(self, env=None, tables=None):
        self.env = env or ENV.copy()
        self.tables = tables or {}

    def execute(self, plan):
        context = self.context(self.tables)
        for step in plan:
            context = getattr(self, step.__class__.__name__.lower())(step, context)
        return context

    def generate(self, expression):
        python_code = Python().generate(expression)
        return compile(python_code, "<string>", "eval")

    def generate_tuple(self, expressions):
        return tuple(self.generate(e) for e in expressions)

    def context(self, tables):
        return Context(tables)

    def table(self, expressions):
        return Table(expressions)

    def scan(self, step, context):
        if step.source:
            return self.scan_table(step)
        return self.scan_csv(step)

    def static(self):
        return self.env

    def scan_table(self, step):
        table = self.tables.get(step.name)
        if not table:
            raise ExecuteError(f"Unknown table: {step.name}")
        return table.reader()

    def scan_csv(self, step):
        with open(step.name) as f:
            return RowReader(csv_reader(f))

    def join(self, step, context):
        if step.method == "HASH":
            return self.hash_join(step, context, self.execute(step.join))
        return self.nested_loop_join(step, context, self.execute(step.join))

    def nested_loop_join(self, _join, source_context, join_context):
        for left in source_context:
            for right in join_context:
                yield left.merge(right)

    def hash_join(self, join, source_context, join_context):
        join_key = self.generate_tuple(join.on.right)
        hash_map = collections.defaultdict(list)

        for row in join_context:
            hash_map[self.generate_tuple(join.on.right)(row)].append(row)

        for left in source_context:
            left_key = self.generate_tuple(join.on.left)(left)
            for right in hash_map.get(left_key, []):
                yield left.merge(right)

    def aggregate(self, step, context):
        groups = {}
        keys = self.generate_tuple(step.group)

        for row in context:
            key = keys(row)
            if key not in groups:
                groups[key] = row.copy()
                for agg in step.aggregations:
                    groups[key][agg.alias_or_name] = agg.this(row)
            else:
                for agg in step.aggregations:
                    groups[key][agg.alias_or_name] = agg.this(
                        row, groups[key][agg.alias_or_name]
                    )

        return groups.values()

    def sort(self, step, context):
        orders = self.generate_tuple(step.key)
        return sorted(context, key=lambda r: orders(r))

    def set_operation(self, step, context):
        left = context
        right = self.execute(step.expression)

        if step.kind == "UNION":
            return itertools.chain(left, right)
        elif step.kind == "INTERSECT":
            return set(left) & set(right)
        elif step.kind == "EXCEPT":
            return set(left) - set(right)
        return []


def _ordered_py(self, expression):
    this = self.sql(expression, "this")
    desc = "True" if expression.args.get("desc") else "False"
    nulls_first = "True" if expression.args.get("nulls_first") else "False"
    return f"ORDERED({this}, {desc}, {nulls_first})"


def _rename(self, e):
    try:
        if "expressions" in e.args:
            this = self.sql(e, "this")
            this = f"{this}, " if this else ""
            return f"{e.key.upper()}({this}{self.expressions(e)})"
        return self.func(e.key, *e.args.values())
    except Exception as ex:
        raise Exception(f"Could not rename {repr(e)}") from ex


def _case_sql(self, expression):
    this = self.sql(expression, "this")
    chain = self.sql(expression, "default") or "None"

    for e in reversed(expression.args["ifs"]):
        true = self.sql(e, "true")
        condition = self.sql(e, "this")
        condition = f"{this} = ({condition})" if this else condition
        chain = f"{true} if {condition} else ({chain})"

    return chain


def _lambda_sql(self, e: exp.Lambda) -> str:
    names = {e.name.lower() for e in e.expressions}

    e = e.transform(
        lambda n: exp.Var(this=n.name)
        if isinstance(n, exp.Identifier) and n.name.lower() in names
        else n
    )

    return f"lambda {self.expressions(e, flat=True)}: {self.sql(e, 'this')}"


class Python(Dialect):
    class Tokenizer(tokens.Tokenizer):
        STRING_ESCAPES = ["\\"]

    class Generator(generator.Generator):
        TRANSFORMS = {
            **{klass: _rename for klass in subclasses(exp.__name__, exp.Binary)},
            **{klass: _rename for klass in exp.ALL_FUNCTIONS},
            exp.Case: _case_sql,
            exp.Alias: lambda self, e: self.sql(e.this),
            exp.Array: inline_array_sql,
            exp.And: lambda self, e: self.binary(e, "and"),
            exp.Between: _rename,
            exp.Boolean: lambda self, e: "True" if e.this else "False",
            exp.Cast: lambda self, e: f"CAST({self.sql(e.this)}, exp.DataType.Type.{e.args['to']})",
            exp.Column: lambda self, e: f"scope[{self.sql(e, 'table') or None}][{self.sql(e.this)}]",
            exp.Distinct: lambda self, e: f"set({self.sql(e, 'this')})",
            exp.Extract: lambda self, e: f"EXTRACT('{e.name.lower()}', {self.sql(e, 'expression')})",
            exp.In: lambda self, e: f"{self.sql(e, 'this')} in ({self.expressions(e, flat=True)})",
            exp.Is: lambda self, e: self.binary(e, "is"),
            exp.Lambda: _lambda_sql,
            exp.Not: lambda self, e: f"not {self.sql(e.this)}",
            exp.Null: lambda *_: "None",
            exp.Or: lambda self, e: self.binary(e, "or"),
            exp.Ordered: _ordered_py,
            exp.Star: lambda *_: "1",
        }
