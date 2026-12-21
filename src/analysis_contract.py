"""V5.2 分析契约：把用户确认的口径编译为不可变契约，并在执行前逐项核对 AST。

本模块是纯服务层：不创建 Provider、不读取 .env、不连接 Streamlit、不访问数据行。
契约只包含用户明确确认或显式选择的内容；未定义的条件保持未知，不由系统猜测。
校验复用现有 SQL AST 白名单（validate_proposal_sql），不扩大任何 SQL 能力。
"""

from dataclasses import dataclass, replace
import hashlib

from sqlglot import exp, parse_one

from src.ai_analysis import AIAnalysisError, encode_json, validate_proposal_sql
from src.agent_semantic import AgentSemanticContext

TABLE_NAME = "uploaded_data"
MAX_FILTER_CHARS = 200

# NULL / 零值处理只接受白名单内已实现的固定规则；其余一律不支持。
NULL_RULE_RATIO_DENOMINATOR_ZERO = "ratio_denominator_zero_null"
SUPPORTED_NULL_RULES = frozenset({NULL_RULE_RATIO_DENOMINATOR_ZERO})

# 每一项契约都有固定中文类别，便于审计；消息不含 SQL 文本、数据值或异常正文。
CONTRACT_TABLE = "CONTRACT_TABLE"
CONTRACT_AGGREGATION = "CONTRACT_AGGREGATION"
CONTRACT_GROUP_BY = "CONTRACT_GROUP_BY"
CONTRACT_FILTER = "CONTRACT_FILTER"
CONTRACT_FIELD = "CONTRACT_FIELD"
CONTRACT_NULL_RULE = "CONTRACT_NULL_RULE"
CONTRACT_PROJECTION = "CONTRACT_PROJECTION"
CONTRACT_UNSUPPORTED = "CONTRACT_UNSUPPORTED"

_MESSAGES = {
    CONTRACT_TABLE: "候选 SQL 的数据表与已确认契约不一致，未执行。",
    CONTRACT_AGGREGATION: "候选 SQL 的指标字段或聚合口径与已确认契约不一致，未执行。",
    CONTRACT_GROUP_BY: "候选 SQL 的分组字段与已确认契约不一致，未执行。",
    CONTRACT_FILTER: "候选 SQL 的过滤条件与用户确认的结果不一致，未执行。",
    CONTRACT_FIELD: "候选 SQL 引用了契约之外的字段，未执行。",
    CONTRACT_NULL_RULE: "候选 SQL 的零值处理与已确认契约不一致，未执行。",
    CONTRACT_PROJECTION: "候选 SQL 的多指标投影与已确认指标集合不一致，未执行。",
    CONTRACT_UNSUPPORTED: "该契约表达式不在当前已实现能力内，未执行；未扩大 SQL 白名单。",
}


@dataclass(frozen=True)
class ContractDiagnostic:
    """契约拒绝的脱敏结构化诊断，只含类别、项目代码与字段名。

    不含 SQL 文本、请求正文、数据值、异常正文、密钥或路径；供评测报告逐案例记录。
    """

    code: str
    category: str
    item: str
    expected_fields: tuple[str, ...] = ()
    actual_fields: tuple[str, ...] = ()


# 分组不匹配专用诊断码：明确区分契约期望分组与候选实际分组。
DIAG_GROUP_BY_MISMATCH = "EXPECTED_VS_ACTUAL_GROUP_BY_MISMATCH"


class ContractError(AIAnalysisError):
    """可展示的契约错误；category 固定，diagnostics 为脱敏结构化诊断。"""

    def __init__(self, category, *, item=None, diagnostics=()):
        super().__init__(_MESSAGES[category], category=category)
        self.item = item or category
        self.diagnostics = tuple(diagnostics) or (
            ContractDiagnostic(code=f"CONTRACT_REJECTED_{category}",
                               category=category, item=self.item),
        )


@dataclass(frozen=True)
class FilterTerm:
    """用户明确选择的单个等值过滤条件，value 为已规范化的字面量文本。"""

    field: str
    op: str
    value_text: str

    def display(self) -> str:
        return f"{self.field} {self.op} {self.value_text}"


@dataclass(frozen=True)
class AnalysisContract:
    """不可变分析契约；所有集合均为 tuple，构造后不提供改写入口。"""

    contract_id: str
    dataset_id: str
    semantic_binding: str
    metric_name: str
    metric_business_name: str
    unit: str
    method: str
    expected_aggregations: tuple[tuple[str, tuple[str, ...], bool], ...]
    expected_groups: tuple[str, ...]
    allowed_fields: tuple[str, ...]
    filters: tuple[FilterTerm, ...]
    null_rules: tuple[str, ...]
    ratio_denominator: str | None
    summary: tuple[str, ...]
    # V5.6 多指标：显式指标集合、逐项投影/定义/校验与多个比率分母；单指标保持默认空值。
    metric_names: tuple[str, ...] = ()
    expected_projections: tuple[str, ...] = ()
    metric_definitions: tuple[str, ...] = ()
    metric_checks: tuple[str, ...] = ()
    ratio_denominators: tuple[str, ...] = ()
    # 逐指标不可变定义，不再用全局签名集合替代别名与表达式绑定。
    metric_bindings: tuple[tuple[str, str, tuple[str, ...], bool], ...] = ()

    def describe(self) -> tuple[str, ...]:
        return self.summary


@dataclass(frozen=True)
class ContractCheck:
    """一次通过的契约校验结果，供报告复核"用户要求什么 vs 实际执行什么"。"""

    contract_id: str
    dataset_id: str
    sql: str
    passed: bool
    checks: tuple[tuple[str, str], ...]

    def describe(self) -> tuple[str, ...]:
        return tuple(f"{item}：{result}" for item, result in self.checks)


def _literal_text(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ContractError(CONTRACT_UNSUPPORTED, item="过滤值类型")
    if isinstance(value, str):
        if not value or len(value) > MAX_FILTER_CHARS or any(ord(ch) < 32 for ch in value):
            raise ContractError(CONTRACT_UNSUPPORTED, item="过滤值格式")
        return exp.Literal.string(value).sql(dialect="duckdb")
    return exp.Literal.number(str(value)).sql(dialect="duckdb")


def _normalize_filters(filters, config):
    terms = []
    for item in filters or ():
        if not isinstance(item, dict) or set(item) != {"field", "op", "value"}:
            raise ContractError(CONTRACT_UNSUPPORTED, item="过滤条件格式")
        field, op, value = item["field"], item["op"], item["value"]
        if field not in config.data["fields"] or config.data["fields"][field]["role"] == "metric":
            raise ContractError(CONTRACT_FIELD, item="过滤字段")
        if not isinstance(op, str) or op.strip() != "=":
            raise ContractError(CONTRACT_UNSUPPORTED, item="过滤操作符")
        terms.append(FilterTerm(field, "=", _literal_text(value)))
    if len({term.field for term in terms}) != len(terms):
        raise ContractError(CONTRACT_UNSUPPORTED, item="重复过滤字段")
    return tuple(sorted(terms, key=lambda term: (term.field, term.value_text)))


def _normalize_null_rules(null_rules, *, is_ratio):
    rules = null_rules or ()
    if not isinstance(rules, (tuple, list, frozenset, set)):
        raise ContractError(CONTRACT_UNSUPPORTED, item="NULL/零值规则格式")
    normalized = tuple(sorted(set(rules)))
    if not set(normalized) <= SUPPORTED_NULL_RULES:
        raise ContractError(CONTRACT_UNSUPPORTED, item="NULL/零值规则")
    if NULL_RULE_RATIO_DENOMINATOR_ZERO in normalized and not is_ratio:
        raise ContractError(CONTRACT_UNSUPPORTED, item="零值规则适用指标")
    return normalized


def build_contract(context: AgentSemanticContext, *, filters=None, null_rules=None) -> AnalysisContract:
    """从已确认的语义上下文编译契约；filters/null_rules 必须由调用方显式传入。

    未传入的过滤与零值规则保持"未定义"，校验时不假定任何条件存在。
    """
    if not isinstance(context, AgentSemanticContext):
        raise ContractError(CONTRACT_UNSUPPORTED, item="语义上下文类型")
    config, spec, metric = context.config, context.spec, context.spec["metric"]
    selection = context.selection

    time_field = config.data["time_buckets"].get(spec["time_bucket"])
    groups = tuple(sorted(field for field in (spec["dimension"], time_field) if field))
    allowed = set(groups)
    if selection is not None:
        # V5.6：每个已确认指标都进入聚合签名并集、字段范围与投影清单，逐项核对。
        allowed.update(selection.source_fields())
        expected_aggs = selection.signatures()
        denominators = selection.denominators()
    else:
        is_ratio = "numerator_field" in metric
        if is_ratio:
            allowed.update((metric["numerator_field"], metric["denominator_field"]))
            expected_aggs = (
                ("SUM", (metric["numerator_field"],), False),
                ("SUM", (metric["denominator_field"],), False),
            )
        else:
            allowed.add(metric["field"])
            expected_aggs = ((metric["aggregation"], (metric["field"],), False),)
        denominators = (metric["denominator_field"],) if is_ratio else ()
    is_ratio = bool(denominators)

    terms = _normalize_filters(filters, config)
    allowed.update(term.field for term in terms)
    rules = _normalize_null_rules(null_rules, is_ratio=is_ratio)

    fingerprint_payload = [
        context.dataset_id, context.binding, spec["metric_name"],
        [list(item) for item in expected_aggs], list(groups),
        [[term.field, term.op, term.value_text] for term in terms], list(rules),
    ]
    if selection is not None:
        fingerprint_payload += [list(selection.names), list(denominators),
                                selection.fingerprint()]
    contract_id = hashlib.sha256(
        encode_json(fingerprint_payload).encode("utf-8")).hexdigest()

    if selection is not None:
        method = "多指标联合（逐项定义）"
        summary = (f"契约编号：{contract_id[:16]}", f"数据集：{context.dataset_id}") \
            + selection.describe() + (
                f"分组维度：{'、'.join(groups) if groups else '无（全表聚合）'}",
                f"过滤条件：{'；'.join(term.display() for term in terms) if terms else '无'}",
                f"NULL/零值规则：{'分母为0返回NULL' if NULL_RULE_RATIO_DENOMINATOR_ZERO in rules else '无'}",
            )
    else:
        method = ("SUM(分子)/SUM(分母)" if is_ratio else f"{metric['aggregation']}(字段)")
        summary = (
            f"契约编号：{contract_id[:16]}",
            f"数据集：{context.dataset_id}",
            f"指标：{spec['metric_name']}（{metric['business_name']}，{method}，单位 {spec['unit']}）",
            f"分组维度：{'、'.join(groups) if groups else '无（全表聚合）'}",
            f"过滤条件：{'；'.join(term.display() for term in terms) if terms else '无'}",
            f"NULL/零值规则：{'分母为0返回NULL' if NULL_RULE_RATIO_DENOMINATOR_ZERO in rules else '无'}",
        )
    return AnalysisContract(
        contract_id=contract_id, dataset_id=context.dataset_id,
        semantic_binding=context.binding, metric_name=spec["metric_name"],
        metric_business_name=metric["business_name"], unit=spec["unit"], method=method,
        expected_aggregations=expected_aggs, expected_groups=groups,
        allowed_fields=tuple(sorted(allowed)), filters=terms, null_rules=rules,
        ratio_denominator=denominators[0] if denominators else None,
        summary=summary,
        metric_names=selection.names if selection is not None else (),
        expected_projections=selection.names if selection is not None else (),
        metric_definitions=selection.describe() if selection is not None else (),
        metric_checks=selection.checks() if selection is not None else (),
        ratio_denominators=denominators,
        metric_bindings=tuple((item.name, item.aggregation_sql, item.source_fields, item.is_ratio)
                              for item in selection.definitions) if selection else ())


def _alias_map(tree):
    mapping = {}
    for alias in tree.find_all(exp.Alias):
        name = alias.alias_or_name
        target = alias.this
        while isinstance(target, exp.Paren):
            target = target.this
        if name and isinstance(target, exp.Column) and name != target.name:
            mapping[name] = target.name
    return mapping


def _resolve(name, alias_map):
    seen = set()
    while name in alias_map and name not in seen:
        seen.add(name)
        name = alias_map[name]
    return name


def _signature(node):
    name = node.sql_name().upper()
    columns = tuple(sorted(column.name for column in node.find_all(exp.Column)))
    return name, columns, bool(node.args.get("distinct"))


def _in_having(node):
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Having):
            return True
        parent = parent.parent
    return False


def _aggregations(tree):
    """投影中的聚合签名；HAVING 内的聚合单独校验，避免零值保护被重复计入。"""
    return tuple(_signature(node) for node in tree.find_all(exp.AggFunc)
                 if not _in_having(node))


def _having_aggregations(tree):
    return tuple(_signature(node) for node in tree.find_all(exp.AggFunc)
                 if _in_having(node))


def _unwrap(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _group_fields(tree, alias_map):
    found = set()
    for group in tree.find_all(exp.Group):
        columns = tuple(group.find_all(exp.Column))
        if not columns:
            raise ContractError(CONTRACT_UNSUPPORTED, item="分组表达式")
        found.update(_resolve(column.name, alias_map) for column in columns)
    return frozenset(found)


def _parse_equality(node, alias_map, out):
    """只解析由 AND /括号连接的等值比较；其他形式视为契约不支持。"""
    if isinstance(node, exp.Paren):
        return _parse_equality(node.this, alias_map, out)
    if isinstance(node, exp.And):
        return (_parse_equality(node.left, alias_map, out)
                and _parse_equality(node.right, alias_map, out))
    if isinstance(node, exp.EQ):
        left, right = node.left, node.right
        if isinstance(left, exp.Column) and isinstance(right, exp.Literal):
            out.append((_resolve(left.name, alias_map), "=", right.sql(dialect="duckdb")))
            return True
        if isinstance(right, exp.Column) and isinstance(left, exp.Literal):
            out.append((_resolve(right.name, alias_map), "=", left.sql(dialect="duckdb")))
            return True
    return False


def _is_zero_guard(node, denominators):
    """识别比率分母非零保护：SUM(分母) <> 0；返回被保护的分母字段或 None。"""
    if not denominators or not isinstance(node, exp.NEQ):
        return None
    left, right = node.left, node.right
    for candidate, literal in ((left, right), (right, left)):
        if not isinstance(candidate, exp.AggFunc) or not isinstance(literal, exp.Literal):
            continue
        if candidate.sql_name().upper() != "SUM" or literal.sql(dialect="duckdb") != "0":
            continue
        argument = _unwrap(candidate.this)
        if not isinstance(argument, exp.Column):
            continue
        fields = {argument.name}
        for denominator in denominators:
            if fields == {denominator}:
                return denominator
    return None


def _filter_terms(tree, alias_map, denominators, expected):
    """收集 WHERE 与 HAVING 中的过滤；零值保护单独归入 null 规则，不计入过滤。

    多指标共享过滤：每一处 WHERE/HAVING 都必须与用户确认的过滤条件完全一致，
    任一子查询私自增删或改变过滤都直接拒绝，不靠集合去重掩盖差异。
    """
    found = []
    for select in tree.find_all(exp.Select):
        direct_tables = [table for table in select.find_all(exp.Table)
                         if table.find_ancestor(exp.Select) is select and table.name.lower() == TABLE_NAME]
        holder = select.args.get("where")
        parsed = []
        if holder is not None:
            # WHERE 引用原始表列，不得被其他子查询的同名投影重定向。
            if not _parse_equality(_unwrap(holder.this), {}, parsed):
                raise ContractError(CONTRACT_UNSUPPORTED, item="过滤表达式")
        if direct_tables:
            if holder is not None and any(column.table and column.table not in
                                          {table.alias_or_name for table in direct_tables}
                                          for column in holder.find_all(exp.Column)):
                raise ContractError(CONTRACT_FILTER)
            if tuple(sorted(parsed)) != tuple(sorted(expected)):
                raise ContractError(CONTRACT_FILTER)
            found.extend(parsed)
        elif holder is not None:
            raise ContractError(CONTRACT_FILTER)
        having = select.args.get("having")
        if having is not None and _is_zero_guard(_unwrap(having.this), denominators) is None:
            raise ContractError(CONTRACT_NULL_RULE if denominators else CONTRACT_FILTER)
    if expected and not found:
        raise ContractError(CONTRACT_FILTER)
    return tuple(sorted(set(found)))


def _guarded_denominators(tree, denominators):
    """返回已出现非零保护的分母集合；用于逐项核对多指标零值规则。"""
    guarded = set()
    for having in tree.find_all(exp.Having):
        for node in having.walk():
            field = _is_zero_guard(node, denominators)
            if field is not None:
                guarded.add(field)
    return frozenset(guarded)


def _projection_aliases(tree):
    return tuple(item.alias_or_name for item in tree.expressions
                 if isinstance(item, exp.Alias) and item.alias_or_name)


def _metric_lineage(node, select, trail=()):
    """在局部 SELECT 内解析引用到原始聚合；保留聚合所属作用域以校验保护。"""
    node = _unwrap(node)
    if isinstance(node, exp.Alias):
        return _metric_lineage(node.this, select, trail)
    if isinstance(node, (exp.AggFunc, exp.Div)):
        return node, select
    if not isinstance(node, exp.Column):
        raise ContractError(CONTRACT_AGGREGATION, item="指标表达式")
    sources = []
    source = select.args.get("from_")
    if source is not None:
        sources.append(source.this)
    sources.extend(join.this for join in select.args.get("joins") or ())
    matches = [source for source in sources if not node.table or source.alias_or_name == node.table]
    if len(matches) != 1 or not isinstance(matches[0], exp.Subquery):
        raise ContractError(CONTRACT_AGGREGATION, item="指标来源")
    sub = matches[0].this
    if not isinstance(sub, exp.Select) or id(sub) in trail:
        raise ContractError(CONTRACT_UNSUPPORTED, item="指标作用域")
    projections = [item for item in sub.expressions if item.alias_or_name == node.name]
    if len(projections) != 1:
        raise ContractError(CONTRACT_PROJECTION)
    return _metric_lineage(projections[0], sub, trail + (id(select),))


def _check_metric_bindings(tree, contract):
    """沿各投影自己的依赖链核对聚合及比率，而不是依赖全局出现过的字段或保护。"""
    if not contract.metric_bindings:
        raise ContractError(CONTRACT_UNSUPPORTED, item="缺少逐指标绑定")

    def aggregate(node, scope, method, field):
        agg, owner = _metric_lineage(node, scope)
        if not isinstance(agg, exp.AggFunc):
            raise ContractError(CONTRACT_AGGREGATION)
        argument = _unwrap(agg.this)
        if (agg.sql_name().upper() != method or not isinstance(argument, exp.Column)
                or argument.name != field or agg.args.get("distinct")):
            raise ContractError(CONTRACT_AGGREGATION)
        # 聚合必须直接读取真实表，不能将其他计算的别名伪装为来源字段。
        source = owner.args.get("from_")
        if (source is None or not isinstance(source.this, exp.Table)
                or source.this.name.lower() != TABLE_NAME or owner.args.get("joins")):
            raise ContractError(CONTRACT_AGGREGATION, item="聚合来源")
        if argument.table and argument.table != source.this.alias_or_name:
            raise ContractError(CONTRACT_AGGREGATION, item="跨作用域聚合")
        groups = owner.args.get("group")
        group_nodes = groups.expressions if groups is not None else []
        if (any(not isinstance(_unwrap(item), exp.Column) for item in group_nodes)
                or sorted(_unwrap(item).name for item in group_nodes) != sorted(contract.expected_groups)):
            raise ContractError(CONTRACT_GROUP_BY)
        return owner

    for name, method, fields, is_ratio in contract.metric_bindings:
        projections = [item for item in tree.expressions if item.alias_or_name == name]
        if len(projections) != 1:
            raise ContractError(CONTRACT_PROJECTION)
        expression = _unwrap(projections[0].this)
        if not is_ratio:
            aggregate(expression, tree, method, fields[0])
            continue
        # 允许通过中间投影重命名，但最终表达式必须仍为已定义分子/分母的除法。
        if isinstance(expression, exp.Column):
            expression, scope = _metric_lineage(expression, tree)
        else:
            scope = tree
        if not isinstance(expression, exp.Div):
            raise ContractError(CONTRACT_AGGREGATION)
        numerator = aggregate(expression.left, scope, "SUM", fields[0])
        denominator = aggregate(expression.right, scope, "SUM", fields[1])
        having = denominator.args.get("having")
        if (having is None or _is_zero_guard(_unwrap(having.this), (fields[1],)) != fields[1]
                or numerator is denominator or numerator.args.get("having") is not None):
            raise ContractError(CONTRACT_NULL_RULE)
        # NULL 保护必须通过该分母所在的 LEFT JOIN 生效，不能靠其他子查询的 HAVING。
        holder = denominator.parent
        join = holder.parent if isinstance(holder, exp.Subquery) else None
        if not isinstance(join, exp.Join) or join.side != "LEFT":
            raise ContractError(CONTRACT_NULL_RULE)
        # 保留同一分组的 NULL-safe 连接；常真或错位的 ON 不构成有效的分母保护。
        base_holder = numerator.parent
        if not isinstance(base_holder, exp.Subquery):
            raise ContractError(CONTRACT_NULL_RULE)
        def key(node):
            node = _unwrap(node)
            if isinstance(node, exp.Column):
                return ("column", node.table, node.name)
            if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
                return ("null", key(node.this))
            if isinstance(node, exp.EQ):
                return ("eq", tuple(sorted((key(node.left), key(node.right)), key=repr)))
            if isinstance(node, (exp.And, exp.Or)):
                kind = "and" if isinstance(node, exp.And) else "or"
                children = []
                for part in (key(node.left), key(node.right)):
                    children.extend(part[1] if part[0] == kind else (part,))
                return (kind, tuple(sorted(children, key=repr)))
            raise ContractError(CONTRACT_NULL_RULE, item="比率分组连接")

        expected = []
        legacy_equalities = []
        for field in contract.expected_groups:
            left = exp.column(field, table=base_holder.alias_or_name)
            right = exp.column(field, table=holder.alias_or_name)
            legacy_equalities.append(exp.EQ(this=left.copy(), expression=right.copy()))
            expected.append(exp.or_(exp.EQ(this=left.copy(), expression=right.copy()),
                                    exp.and_(exp.Is(this=left.copy(), expression=exp.Null()),
                                             exp.Is(this=right.copy(), expression=exp.Null()))))
        actual_key = key(join.args.get("on"))
        if not expected or (actual_key != key(exp.and_(*expected))
                            and (contract.metric_names or actual_key != key(exp.and_(*legacy_equalities)))):
            raise ContractError(CONTRACT_NULL_RULE, item="比率分组连接")


def _check_single_metric_output(tree, contract):
    """保留单指标重命名/无别名兼容，但输出必须只有分组及一个真实指标表达式。"""
    outputs = []
    groups = []
    for item in tree.expressions:
        value = _unwrap(item.this if isinstance(item, exp.Alias) else item)
        if isinstance(value, exp.Column) and value.name in contract.expected_groups:
            groups.append(value.name)
        else:
            outputs.append(value)
    if len(outputs) != 1 or sorted(groups) != sorted(contract.expected_groups):
        raise ContractError(CONTRACT_PROJECTION)
    names = [item.alias_or_name for item in tree.expressions if item.alias_or_name]
    if len(names) != len(set(names)):
        raise ContractError(CONTRACT_PROJECTION)
    for item in tree.expressions:
        if item.alias_or_name == contract.metric_name:
            named = _unwrap(item.this if isinstance(item, exp.Alias) else item)
            if named is not outputs[0]:
                raise ContractError(CONTRACT_PROJECTION)
    value = outputs[0]
    # 既有等价变异只接受乘以恒等元1，不把任意算术包装误当作聚合本身。
    while isinstance(value, exp.Mul):
        left, right = _unwrap(value.left), _unwrap(value.right)
        if isinstance(right, exp.Literal) and not right.is_string and right.this == "1":
            value = left
        elif isinstance(left, exp.Literal) and not left.is_string and left.this == "1":
            value = right
        else:
            raise ContractError(CONTRACT_AGGREGATION)
    ratio = bool(contract.ratio_denominator)
    fields = ((contract.expected_aggregations[0][1][0], contract.ratio_denominator) if ratio
              else contract.expected_aggregations[0][1])
    metric = "__single_metric_output"
    candidate = tree.copy()
    candidate.set("expressions", [exp.alias_(value.copy(), metric)])
    bound = replace(contract, metric_bindings=((metric, contract.expected_aggregations[0][0], fields, ratio),))
    _check_metric_bindings(candidate, bound)


def validate_contract(sql, frame, contract: AnalysisContract) -> ContractCheck:
    """在现有白名单校验之后，逐项核对契约；任一不符即拒绝，不返回可执行结果。"""
    canonical = validate_proposal_sql(sql, frame)
    try:
        tree = parse_one(canonical, read="duckdb")
    except Exception:
        raise ContractError(CONTRACT_UNSUPPORTED, item="SQL结构") from None

    tables = {table.name.lower() for table in tree.find_all(exp.Table)}
    if tables != {TABLE_NAME}:
        raise ContractError(CONTRACT_TABLE)

    alias_map = _alias_map(tree)
    denominators = contract.ratio_denominators or (
        (contract.ratio_denominator,) if contract.ratio_denominator else ())

    if tuple(sorted(_aggregations(tree))) != tuple(sorted(contract.expected_aggregations)):
        raise ContractError(CONTRACT_AGGREGATION)
    # HAVING 中只允许已定义的分母非零保护所用聚合，不能夹带其他口径。
    having_aggs = _having_aggregations(tree)
    allowed_having = {("SUM", (denominator,), False) for denominator in denominators}
    for signature in having_aggs:
        if signature not in allowed_having:
            raise ContractError(CONTRACT_AGGREGATION, item="过滤内聚合口径")
    # V5.6 多指标契约逐项核对投影：别名必须恰好对应每个已确认指标。
    if contract.metric_names:
        aliases = _projection_aliases(tree)
        if (len(aliases) != len(contract.expected_projections)
                or len(tree.expressions) != len(contract.expected_projections) + len(contract.expected_groups)
                or frozenset(aliases) != frozenset(contract.expected_projections)):
            raise ContractError(CONTRACT_PROJECTION)

    actual_groups = _group_fields(tree, alias_map)
    if actual_groups != frozenset(contract.expected_groups):
        # 结构化诊断只记录字段名，用于区分"期望分组"与"实际分组"，不记录 SQL 或数据值。
        raise ContractError(CONTRACT_GROUP_BY, diagnostics=(
            ContractDiagnostic(code=DIAG_GROUP_BY_MISMATCH,
                               category=CONTRACT_GROUP_BY, item="分组字段",
                               expected_fields=tuple(contract.expected_groups),
                               actual_fields=tuple(sorted(actual_groups))),
        ))

    if contract.metric_names:
        group_outputs = [item for item in tree.expressions if not isinstance(item, exp.Alias)]
        if (any(not isinstance(_unwrap(item), exp.Column) for item in group_outputs)
                or sorted(_unwrap(item).name for item in group_outputs) != sorted(contract.expected_groups)):
            raise ContractError(CONTRACT_PROJECTION)
    expected_filters = tuple((term.field, term.op, term.value_text) for term in contract.filters)
    if tuple(sorted(_filter_terms(tree, alias_map, denominators, expected_filters))) \
            != tuple(sorted(expected_filters)):
        raise ContractError(CONTRACT_FILTER)

    allowed = set(contract.allowed_fields) | set(alias_map)
    allowed.update(alias.alias_or_name for alias in tree.find_all(exp.Alias) if alias.alias_or_name)
    for column in tree.find_all(exp.Column):
        if column.name not in allowed:
            raise ContractError(CONTRACT_FIELD)

    # 声明了零值规则则每个比率分母都必须且只能出现非零保护；未声明则不允许该结构。
    guarded = _guarded_denominators(tree, denominators)
    if NULL_RULE_RATIO_DENOMINATOR_ZERO in contract.null_rules:
        if guarded != frozenset(denominators):
            raise ContractError(CONTRACT_NULL_RULE, item="缺少分母非零保护")
    elif guarded:
        raise ContractError(CONTRACT_NULL_RULE, item="未声明的零值处理")

    if contract.metric_names:
        _check_metric_bindings(tree, contract)
    else:
        _check_single_metric_output(tree, contract)

    checks = (
        ("数据表", "通过"), ("指标与聚合口径", "通过"), ("分组字段", "通过"),
        ("过滤条件", "通过"), ("字段范围", "通过"), ("NULL/零值规则", "通过"),
    )
    if contract.metric_names:
        checks += (("多指标投影逐项核对", "通过"), ("比率零值规则逐项核对", "通过"))
    return ContractCheck(contract.contract_id, contract.dataset_id, canonical, True, checks)


def contract_validator(contract: AnalysisContract):
    """返回可注入 generate_sql 的校验回调；失败即拒绝，不让候选 SQL 进入审批。"""
    def validate(sql, frame):
        return validate_contract(sql, frame, contract).sql
    return validate


def build_contract_report(contract: AnalysisContract | None, check: ContractCheck | None,
                          executed_sql: tuple[str, ...], *, failure_category=None) -> dict:
    """组织报告的契约内容、实际 SQL 与校验结果；只引用传入对象，不访问数据行。"""
    if contract is None:
        return {"contract": (), "sql": tuple(executed_sql), "check": (),
                "result": "未启用分析契约", "failure": failure_category or ""}
    result = "通过" if check is not None and check.passed else ("未通过" if failure_category else "未执行")
    return {
        "contract": contract.describe(),
        "sql": tuple(executed_sql),
        "check": check.describe() if check is not None else (),
        "result": result,
        "failure": failure_category or "",
    }
