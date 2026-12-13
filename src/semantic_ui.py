"""V5 Alpha 口径工作台页面：本地语义导入、歧义确认、受控 SQL 与依据追踪。

本区域不创建 Provider、不读取 .env、不发起网络请求；执行仍复用现有安全执行器。
"""

import hashlib

import streamlit as st

from src.ai_analysis import AIAnalysisError
from src.semantic_v5 import (
    EXAMPLE_SEMANTIC_JSON, MAX_CONFIG_BYTES, SemanticError, build_evidence,
    build_plan, detect_ambiguities, execute_plan, parse_semantic_config, resolve_spec,
)
from src.sql_analysis import SQLAnalysisError


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _field_options(config):
    return tuple(name for name, field in config.data["fields"].items()
                 if field["role"] in {"dimension", "date", "identifier"})


def _describe_spec(spec):
    metric = spec["metric"]
    lines = [
        f"指标：{spec['metric_name']}（{metric['business_name']}）；含义：{metric['meaning']}",
        f"聚合口径：{spec['aggregation']}",
        f"单位：{spec['unit']}",
        f"分组维度：{spec['dimension'] or '无（全表聚合）'}",
        f"时间粒度：{spec['time_bucket'] or '未使用'}",
    ]
    if "field" in metric:
        lines.append(f"来源字段：{metric['field']}")
    else:
        lines.append(f"来源字段：{metric['numerator_field']} / {metric['denominator_field']}")
    return lines


def _render_evidence(evidence):
    st.write("依据追踪（步骤、SQL、字段、过滤条件、聚合口径）")
    st.text(f"步骤：{evidence.step}；指标：{evidence.metric}；聚合口径：{evidence.aggregation}")
    st.text(f"单位：{evidence.unit}；分组维度：{'、'.join(evidence.dimensions) or '无'}"
            f"；时间粒度：{evidence.time_bucket or '未使用'}")
    st.text(f"过滤条件：{evidence.filter_text}")
    st.text(f"引用字段：{'、'.join(evidence.fields) if evidence.fields else '无'}")
    st.code(evidence.sql, language="sql")
    st.text(f"覆盖说明：{evidence.coverage}")
    st.write("本地事实（只引用实际返回的单元格）")
    for fact in evidence.facts:
        st.text(fact)
    if evidence.partial or evidence.truncated:
        st.warning("本报告只覆盖实际返回并写入报告的结果；存在截断或部分覆盖时，不能代表未返回的数据。")
    for note in evidence.notes:
        st.caption(note)


def render_semantic_workbench(frame, dataset_key):
    """在现有分析流程之后渲染；控件键均带数据集摘要，切换文件后旧状态自动失效。"""
    st.subheader("业务口径分析（V5 Alpha）")
    st.caption("本区域只使用本地语义定义生成受控 SELECT，不调用模型；字段、指标和单位未定义时保持未知，不会自动补全。")

    config_slot = "semantic_v5_config_text_" + dataset_key
    active_slot = "semantic_v5_active_" + dataset_key
    upload = st.file_uploader("导入业务语义 JSON（可重新导入覆盖）", type=["json"],
                              key="semantic_v5_upload_" + dataset_key)
    if upload is not None and getattr(upload, "name", "").lower().endswith(".json"):
        raw = upload.getvalue()
        if len(raw) > MAX_CONFIG_BYTES:
            st.error("语义 JSON 超过 64 KB，请精简后重试。")
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                st.error("语义 JSON 必须是 UTF-8 文本。")
            else:
                if st.session_state.get(config_slot) != text:
                    st.session_state[config_slot] = text
                    st.rerun()
    config_text = st.text_area("业务语义 JSON（编辑后可重新校验载入）",
                               value=st.session_state.get(config_slot, EXAMPLE_SEMANTIC_JSON),
                               height=220, key=config_slot)
    st.download_button("下载示例语义 JSON", data=EXAMPLE_SEMANTIC_JSON,
                       file_name="semantic_income.json", mime="application/json",
                       key="semantic_v5_download_" + dataset_key)
    if st.button("校验并载入语义定义", key="semantic_v5_load_" + dataset_key):
        try:
            config = parse_semantic_config(config_text, frame)
        except SemanticError as exc:
            st.error(str(exc))
        else:
            st.session_state[active_slot] = config
            st.session_state.pop("semantic_v5_state", None)
            st.success(f"语义定义已载入：{len(config.data['fields'])} 个字段、"
                       f"{len(config.data['metrics'])} 个指标。")

    config = st.session_state.get(active_slot)
    if config is None:
        st.info("请先校验并载入语义定义。未载入时本区域不会生成 SQL 或调用模型。")
        return
    st.caption(f"当前语义定义指纹：{config.fingerprint[:16]}；配置变化会使旧口径确认与审批失效。")

    question = st.text_area("分析问题（本区域不做自然语言生成，只按已定义口径建 SQL）",
                            key="semantic_v5_question_" + dataset_key)
    filter_field = st.selectbox("过滤字段（可选）", ["（无）"] + list(_field_options(config)),
                                key="semantic_v5_filter_field_" + dataset_key)
    filter_value = ""
    if filter_field != "（无）":
        filter_value = st.text_input("过滤值（精确等于，最多 200 字符）",
                                     key="semantic_v5_filter_value_" + dataset_key)
    filter_field = None if filter_field == "（无）" else filter_field

    context = _digest("|".join([dataset_key, config.json_text, question.strip(),
                                filter_field or "", filter_value.strip()]))[:24]
    state = st.session_state.get("semantic_v5_state")
    if not state or state.get("context") != context:
        state = {"context": context, "choices": {}, "plan": None, "result": None,
                 "evidence": None, "error": None}
        st.session_state["semantic_v5_state"] = state

    if not question.strip():
        st.info("请输入问题后检查口径；检查完成前不会生成或执行 SQL。")
        return
    # 只有用户明确选了过滤字段并填了值，才算"已确认筛选条件"；值本身不进入消歧。
    confirmed_fields = {filter_field} if filter_field and filter_value.strip() else None
    try:
        ambiguities = detect_ambiguities(config, question, filter_fields=confirmed_fields)
    except SemanticError as exc:
        st.error(str(exc))
        return
    if ambiguities:
        st.warning("检测到关键歧义；选择并确认前不会生成可执行 SQL。")
        for ambiguity in ambiguities:
            if not ambiguity.options:
                st.warning(ambiguity.prompt)
                continue
            choice = st.selectbox(ambiguity.prompt, ["（请选择）"] + list(ambiguity.options),
                                  key=f"semantic_v5_choice_{context}_{ambiguity.id}")
            if choice != "（请选择）":
                state["choices"][ambiguity.id] = choice
            else:
                state["choices"].pop(ambiguity.id, None)

    spec = None
    try:
        spec = resolve_spec(config, question, state["choices"],
                            filter_fields=confirmed_fields)
    except SemanticError as exc:
        st.info(str(exc))
    if spec is not None:
        st.write("本次拟采用的口径")
        for line in _describe_spec(spec):
            st.text(line)
    context_confirmed = st.checkbox("我确认采用上述指标、维度、单位、聚合方式及时间粒度",
                                    disabled=spec is None,
                                    key="semantic_v5_context_confirm_" + context)
    if st.button("生成受控 SQL（不调用模型）", disabled=spec is None or not context_confirmed,
                 key="semantic_v5_generate_" + context):
        state["plan"] = state["result"] = state["evidence"] = None
        state["error"] = None
        try:
            state["plan"] = build_plan(frame, config, dataset_key, question, state["choices"],
                                       filter_field=filter_field, filter_value=filter_value,
                                       confirmed=context_confirmed)
        except (SemanticError, AIAnalysisError, SQLAnalysisError) as exc:
            state["error"] = str(exc)
    if state.get("error"):
        st.error(state["error"])

    plan = state.get("plan")
    if plan is None:
        return
    st.write("受控 SQL 草案（已通过现有 AST 白名单和字段校验，尚未执行）")
    st.code(plan.sql, language="sql")
    st.caption(f"口径绑定：{plan.binding[:16]}；问题、语义配置、过滤条件或数据集变化后必须重新确认。")
    execute_confirmed = st.checkbox("我已审核 SQL，确认在本机执行",
                                    key="semantic_v5_execute_consent_" + plan.binding)
    if st.button("执行受控 SQL", disabled=not execute_confirmed,
                 key="semantic_v5_execute_" + plan.binding):
        state["result"] = state["evidence"] = None
        try:
            state["result"] = execute_plan(
                frame, plan, dataset_id=dataset_key, config=config, question=question,
                choices=state["choices"], filter_field=filter_field, filter_value=filter_value,
                confirmed=execute_confirmed)
            state["evidence"] = build_evidence(plan, state["result"])
        except (SemanticError, AIAnalysisError, SQLAnalysisError) as exc:
            state["error"] = str(exc)
    if state.get("result") is None:
        return
    st.metric("V5 查询返回行数", len(state["result"].data))
    st.dataframe(state["result"].data, hide_index=True)
    if state["result"].truncated:
        st.warning("安全执行器截断了结果，仅展示前 1000 行；未返回行不在报告中。")
    if state.get("evidence") is not None:
        _render_evidence(state["evidence"])
