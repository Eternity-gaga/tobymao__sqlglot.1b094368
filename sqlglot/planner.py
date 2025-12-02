from __future__ import annotations

import itertools
import math
import typing as t

from sqlglot import alias, exp
from sqlglot.errors import UnsupportedError
from sqlglot.optimizer.eliminate_joins import join_condition


class Plan:
    def __init__(self, expression: exp.Expression) -> None:
        self.expression = expression.copy()
        self.root = Step.from_expression(self.expression)
        self._dag: t.Dict[Step, t.Set[Step]] = {}

    @property
    def dag(self) -> t.Dict[Step, t.Set[Step]]:
        if not self._dag:
            dag: t.Dict[Step, t.Set[Step]] = {}
            nodes = {self.root}

            while nodes:
                node = nodes.pop()
                dag[node] = set()
                for dep in node.dependencies:
                    dag[node].add(dep)
                    nodes.add(dep)
            self._dag = dag

        return self._dag

    @property
    def leaves(self) -> t.Iterator[Step]:
        return (node for node, deps in self.dag.items() if not deps)

    def __repr__(self) -> str:
        return f"Plan\n----\n{repr(self.root)}"


class Step:
    def __init__(self) -> None:
        self.dependencies: t.Set[Step] = set()
        self.projections: t.List[exp.Expression] = []
        self.name: t.Optional[str] = None
        self.condition: t.Optional[exp.Expression] = None

    @classmethod
    def from_expression(cls, expression: exp.Expression, ctes: t.Optional[t
        .Dict[str, Step]]=None) -> Step:
        if isinstance(expression, exp.Select):
            step = cls._from_select(expression, ctes)
        elif isinstance(expression, exp.Union):
            step = SetOperation.from_expression(expression, ctes)
        elif isinstance(expression, (exp.Table, exp.Subquery)):
            step = Scan.from_expression(expression, ctes)
        else:
            raise UnsupportedError(f"Unsupported expression type: {type(expression)}")

        if isinstance(expression, exp.Subqueryable):
            step.projections = expression.selects
            if expression.args.get("where"):
                step.condition = expression.args["where"]

        return step

    @classmethod
    def _from_select(cls, expression: exp.Select, ctes: t.Optional[t.Dict[str, Step]]) -> Step:
        if expression.args.get("group"):
            step = Aggregate()
            step.group = {e.sql(): e for e in expression.args["group"].expressions}
            step.aggregations = [
                e for e in expression.selects if isinstance(e, exp.AggFunc)
            ]
        else:
            step = Step()

        if expression.args.get("joins"):
            join_step = Join.from_joins(expression.joins, ctes)
            step.add_dependency(join_step)
        elif expression.args.get("from"):
            from_step = Scan.from_expression(expression.args["from"].this, ctes)
            step.add_dependency(from_step)

        if expression.args.get("order"):
            sort_step = Sort()
            sort_step.key = expression.args["order"].expressions
            step.add_dependency(sort_step)

        return step

    def add_dependency(self, dependency: Step) -> None:
        self.dependencies.add(dependency)

    def __repr__(self) -> str:
        return self.to_s()

    def to_s(self, level: int = 0) -> str:
        indent = "  " * level
        lines = [f"{indent}- {self.type_name}: {self.name or ''} ({self.id})"]
        lines.extend(f"{indent}  {line}" for line in self._to_s("  "))
        
        if self.projections:
            lines.append(f"{indent}  Projections:")
            lines.extend(f"{indent}    - {p.sql()}" for p in self.projections)
        
        if self.dependencies:
            lines.append(f"{indent}  Dependencies:")
            for dep in self.dependencies:
                lines.append(dep.to_s(level + 2))
        
        return "\n".join(lines)

    @property
    def type_name(self) -> str:
        return self.__class__.__name__

    @property
    def id(self) -> str:
        return str(id(self))

    def _to_s(self, _indent: str) -> t.List[str]:
        return []


class Scan(Step):
    @classmethod
    def from_expression(
        cls, expression: exp.Expression, ctes: t.Optional[t.Dict[str, Step]] = None
    ) -> Step:
        table = expression
        alias_ = expression.alias_or_name

        if isinstance(expression, exp.Subquery):
            table = expression.this
            step = Step.from_expression(table, ctes)
            step.name = alias_
            return step

        step = Scan()
        step.name = alias_
        step.source = expression
        if ctes and table.name in ctes:
            step.add_dependency(ctes[table.name])

        return step

    def __init__(self) -> None:
        super().__init__()
        self.source: t.Optional[exp.Expression] = None

    def _to_s(self, indent: str) -> t.List[str]:
        return [f"{indent}Source: {self.source.sql() if self.source else '-static-'}"]  # type: ignore


class Join(Step):
    @classmethod
    def from_joins(
        cls, joins: t.Iterable[exp.Join], ctes: t.Optional[t.Dict[str, Step]] = None
    ) -> Step:
        step = Join()

        for join in joins:
            source_key, join_key, condition = join_condition(join)
            step.joins[join.this.alias_or_name] = {
                "side": join.side,
                "join_key": join_key,
                "source_key": source_key,
                "condition": condition,
            }

            step.add_dependency(Scan.from_expression(join.this, ctes))

        return step

    def __init__(self) -> None:
        super().__init__()
        self.joins: t.Dict[str, t.Dict[str, t.List[str] | exp.Expression]] = {}

    def _to_s(self, indent: str) -> t.List[str]:
        lines = []
        for name, join in self.joins.items():
            lines.append(f"{indent}{name}: {join['side']}")
            if join.get("condition"):
                lines.append(f"{indent}On: {join['condition'].sql()}")  # type: ignore
        return lines


class Aggregate(Step):
    def __init__(self) -> None:
        super().__init__()
        self.aggregations: t.List[exp.Expression] = []
        self.operands: t.Tuple[exp.Expression, ...] = ()
        self.group: t.Dict[str, exp.Expression] = {}
        self.source: t.Optional[str] = None

    def _to_s(self, indent: str) -> t.List[str]:
        lines = [f"{indent}Aggregations:"]

        for expression in self.aggregations:
            lines.append(f"{indent}  - {expression.sql()}")

        if self.group:
            lines.append(f"{indent}Group:")
            for expression in self.group.values():
                lines.append(f"{indent}  - {expression.sql()}")
        if self.condition:
            lines.append(f"{indent}Having:")
            lines.append(f"{indent}  - {self.condition.sql()}")
        if self.operands:
            lines.append(f"{indent}Operands:")
            for expression in self.operands:
                lines.append(f"{indent}  - {expression.sql()}")

        return lines


class Sort(Step):
    def __init__(self) -> None:
        super().__init__()
        self.key = None

    def _to_s(self, indent: str) -> t.List[str]:
        lines = [f"{indent}Key:"]

        for expression in self.key:  # type: ignore
            lines.append(f"{indent}  - {expression.sql()}")

        return lines


class SetOperation(Step):
    def __init__(
        self,
        op: t.Type[exp.Expression],
        left: str | None,
        right: str | None,
        distinct: bool = False,
    ) -> None:
        super().__init__()
        self.op = op
        self.left = left
        self.right = right
        self.distinct = distinct

    @classmethod
    def from_expression(
        cls, expression: exp.Expression, ctes: t.Optional[t.Dict[str, Step]] = None
    ) -> Step:
        assert isinstance(expression, exp.Union)
        left = Step.from_expression(expression.left, ctes)
        right = Step.from_expression(expression.right, ctes)
        step = cls(
            op=expression.__class__,
            left=left.name,
            right=right.name,
            distinct=bool(expression.args.get("distinct")),
        )
        step.add_dependency(left)
        step.add_dependency(right)
        return step

    def _to_s(self, indent: str) -> t.List[str]:
        lines = []
        if self.distinct:
            lines.append(f"{indent}Distinct: {self.distinct}")
        return lines

    @property
    def type_name(self) -> str:
        return self.op.__name__
