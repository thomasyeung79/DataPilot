"""OpenCode MM-01/02/03 离线复现：不读取配置文件，不调用真实模型。"""
import json
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from src.agent_semantic import build_agent_semantic, step_ambiguities
from src.agent_runner import AgentRunner, AgentError, AgentState
from src.analysis_contract import (build_contract, validate_contract, contract_validator,
                                   ContractError)
from src.ai_analysis import generate_sql, execute_proposal
from src.evaluation import load_demo_frame
from src.llm_provider import RequestBudget
from src.semantic_v5 import EXAMPLE_SEMANTIC_JSON, parse_semantic_config, build_plan


class MultiMetricReviewTests(unittest.TestCase):
    def setUp(self):
        self.frame = load_demo_frame()
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        # 两个比率共享分母，必须逐路验证，不能按字段集合去重。
        raw['metrics']['second_rate'] = dict(raw['metrics']['weighted_hourly'], business_name='第二时薪')
        self.config = parse_semantic_config(json.dumps(raw), self.frame)
        self.names = ('total_income', 'total_hours', 'weighted_hourly', 'second_rate')
        self.goal = '按地点统计总收入、总工时和加权时薪'
        self.choices = {'dimension': 'dimension:location'}
        self.filters = ({'field': 'month', 'op': '=', 'value': '2026-01'},)
        self.zero = ('ratio_denominator_zero_null',)
        self.context = build_agent_semantic(self.config, 'demo', self.goal, self.choices,
                                           metric_names=self.names, filters=self.filters)
        self.contract = build_contract(self.context, filters=self.filters, null_rules=self.zero)
        self.plan = build_plan(self.frame, self.config, 'demo', self.goal, self.choices,
                               confirmed=True, metric_names=self.names, zero_rules=self.zero,
                               filter_field='month', filter_value='2026-01')
        self.sql = self.plan.sql

    def reject(self, sql, category):
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, self.frame, self.contract)
        self.assertEqual(raised.exception.category, category)

    def test_generated_filtered_sql_to_contract_and_isolated_execution(self):
        provider = Mock()
        provider.complete_json.return_value = json.dumps({'sql': self.sql, 'explanation': '已确认口径'})
        proposal = generate_sql(self.frame, self.goal, provider, confirmed=True,
                                extra_validator=contract_validator(self.contract))
        validate_contract(proposal.sql, self.frame, self.contract)
        result = execute_proposal(self.frame, proposal, confirmed=True).data.set_index('location')
        self.assertEqual(set(result.index), {'A', 'B', 'C'})
        self.assertEqual(result.loc['A', 'total_income'], 100)
        self.assertEqual(result.loc['A', 'weighted_hourly'], 50)
        self.assertTrue(pd.isna(result.loc['C', 'weighted_hourly']))

    def test_each_scope_requires_exact_filter(self):
        token = ' WHERE "month" = \'2026-01\''
        self.assertEqual(self.sql.count(token), 3)
        for index in range(3):
            for replacement in ('', ' WHERE "month" = \'2026-02\'',
                                token + ' AND "location" = \'A\''):
                parts = self.sql.split(token)
                candidate = token.join(parts[:index + 1]) + replacement + token.join(parts[index + 1:])
                with self.subTest(scope=index, modification=replacement):
                    self.reject(candidate, 'CONTRACT_FILTER')

    def test_filter_cannot_be_redirected_by_projection_alias(self):
        context = build_agent_semantic(self.config, 'demo', '按月统计总收入',
                                        {'metric': 'metric:total_income', 'time': 'time:按月',
                                         'dimension': 'dimension:none'}, filters=self.filters)
        contract = build_contract(context, filters=self.filters)
        sql = ('SELECT "month" AS "location", SUM("income") AS "total_income" '
               'FROM uploaded_data WHERE "location" = \'2026-01\' GROUP BY "month"')
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, self.frame, contract)
        self.assertEqual(raised.exception.category, 'CONTRACT_FILTER')

    def test_swapped_metric_expressions(self):
        candidate = self.sql.replace('t."total_income" AS "total_income"', 't."total_hours" AS "total_income"')
        candidate = candidate.replace('t."total_hours" AS "total_hours"', 't."total_income" AS "total_hours"')
        self.reject(candidate, 'CONTRACT_AGGREGATION')

    def test_swapped_ratio_numerator_denominator(self):
        self.reject(self.sql.replace('t."num_total_0" / d0."den_total_0"',
                                     'd0."den_total_0" / t."num_total_0"'), 'CONTRACT_AGGREGATION')

    def test_duplicate_and_extra_projections(self):
        for extra in (', t."total_income" AS "total_income"', ', t."total_income"', ', t."location"'):
            candidate = self.sql.replace(' FROM (', extra + ' FROM (', 1)
            with self.subTest(extra=extra):
                self.reject(candidate, 'CONTRACT_PROJECTION')

    def test_other_ratio_guard_cannot_cover_missing_guard(self):
        self.reject(self.sql.replace(' HAVING SUM("hours") <> 0', '', 1), 'CONTRACT_NULL_RULE')

    def test_different_denominator_guards_cannot_be_exchanged(self):
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw['metrics']['second_rate'] = dict(raw['metrics']['weighted_hourly'],
                                             business_name='工时收入比', numerator_field='hours', denominator_field='income')
        config = parse_semantic_config(json.dumps(raw), self.frame)
        context = build_agent_semantic(config, 'demo', self.goal, self.choices, metric_names=self.names)
        contract = build_contract(context, null_rules=self.zero)
        plan = build_plan(self.frame, config, 'demo', self.goal, self.choices, confirmed=True,
                          metric_names=self.names, zero_rules=self.zero)
        self.assertTrue(validate_contract(plan.sql, self.frame, contract).passed)
        sql = plan.sql.replace('HAVING SUM("hours")', 'HAVING SUM("temporary_marker")')
        sql = sql.replace('HAVING SUM("income")', 'HAVING SUM("hours")')
        sql = sql.replace('HAVING SUM("temporary_marker")', 'HAVING SUM("income")')
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, self.frame, contract)
        self.assertEqual(raised.exception.category, 'CONTRACT_NULL_RULE')

    def test_generator_rejects_missing_guard_before_execution(self):
        provider = Mock()
        provider.complete_json.return_value = json.dumps({
            'sql': self.sql.replace(' HAVING SUM("hours") <> 0', '', 1), 'explanation': '已确认口径'})
        with patch('src.ai_analysis.run_query') as executor:
            with self.assertRaises(ContractError) as raised:
                generate_sql(self.frame, self.goal, provider, confirmed=True,
                              extra_validator=contract_validator(self.contract))
            executor.assert_not_called()
        self.assertEqual(raised.exception.category, 'CONTRACT_NULL_RULE')

    def test_guard_must_apply_to_actual_denominator_scope(self):
        candidate = self.sql.replace('d0."den_total_0" AS "weighted_hourly"', 't."total_hours" AS "weighted_hourly"')
        self.reject(candidate, 'CONTRACT_NULL_RULE')

    def test_guard_expression_cannot_disguise_another_calculation(self):
        self.reject(self.sql.replace('HAVING SUM("hours") <> 0',
                                     'HAVING SUM("hours" * 0) <> 0', 1), 'CONTRACT_NULL_RULE')

    def test_reordered_internal_aliases_keep_valid_lineage(self):
        sql = self.sql.replace('num_total_0', 'numerator_alias').replace('den_total_0', 'denominator_alias')
        self.assertTrue(validate_contract(sql, self.frame, self.contract).passed)

    def test_non_left_join_cannot_preserve_zero_groups(self):
        self.reject(self.sql.replace(' LEFT JOIN ', ' JOIN ', 1), 'CONTRACT_NULL_RULE')

    def test_wrong_join_key_cannot_supply_denominator(self):
        sql = self.sql.replace('d0."location"', 't."location"')
        self.reject(sql, 'CONTRACT_NULL_RULE')

    def test_confirmed_filter_dimension_is_not_step_ambiguity(self):
        goal = '地点总收入与总工时'
        context = build_agent_semantic(self.config, 'demo', goal, {},
                                       metric_names=('total_income', 'total_hours'),
                                       filters=({'field': 'location', 'op': '=', 'value': 'A'},))
        self.assertFalse(step_ambiguities(context, goal))

    def test_agent_rejects_metric_swap_before_execution(self):
        sql = self.sql.replace('t."total_income" AS "total_income"', 't."total_hours" AS "total_income"')
        sql = sql.replace('t."total_hours" AS "total_hours"', 't."total_income" AS "total_hours"')
        provider = Mock(last_metrics=None)
        provider.complete_json.side_effect = [json.dumps({'steps': [{'title': '按地点分析', 'question': self.goal}]}),
                                              json.dumps({'sql': sql, 'explanation': '已确认口径'})]
        runner = AgentRunner(self.frame, 'demo', self.goal, provider, RequestBudget(),
                             semantic=self.context, contract=self.contract)
        runner.plan(dataset_id='demo', command_id='plan', confirmed=True)
        runner.approve_plan(dataset_id='demo', command_id='approve', confirmed=True)
        with patch('src.agent_tools.execute_proposal') as executor:
            with self.assertRaises(AgentError):
                runner.generate_step(dataset_id='demo', command_id='generate', confirmed=True)
            executor.assert_not_called()
        self.assertEqual(runner.snapshot().failure_detail.category, 'CONTRACT_AGGREGATION')
        self.assertEqual(runner.snapshot().state, AgentState.FAILED)

    def test_step_still_blocks_time_and_group_ambiguity(self):
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw['fields']['year'] = dict(raw['fields']['month'], business_name='年份')
        raw['time_buckets']['按年'] = 'year'
        config = parse_semantic_config(json.dumps(raw), self.frame.assign(year='2026'))
        context = build_agent_semantic(config, 'demo', self.goal, self.choices, metric_names=self.names[:3])
        pending = step_ambiguities(context, '按时间统计总收入和平均工时')
        self.assertIn('time', [item.id for item in pending])
        no_group = build_agent_semantic(config, 'demo', '统计总收入',
                                         {}, metric_names=('total_income',))
        self.assertIn('dimension', [item.id for item in step_ambiguities(no_group, '地点总收入')])

    def test_agent_step_with_confirmed_multi_metrics_and_filter(self):
        self.assertFalse(step_ambiguities(self.context, self.goal))
        provider = Mock(last_metrics=None)
        provider.complete_json.side_effect = [json.dumps({'steps': [{'title': '按地点分析', 'question': self.goal}]}),
                                              json.dumps({'sql': self.sql, 'explanation': '已确认口径'})]
        runner = AgentRunner(self.frame, 'demo', self.goal, provider, RequestBudget(),
                             semantic=self.context, contract=self.contract)
        runner.plan(dataset_id='demo', command_id='plan', confirmed=True)
        runner.approve_plan(dataset_id='demo', command_id='approve', confirmed=True)
        draft = runner.generate_step(dataset_id='demo', command_id='generate', confirmed=True)
        with self.assertRaises(AgentError) as raised:
            runner.execute_step(dataset_id='demo', command_id='no-approval', proposal_id=draft.proposal_id)
        self.assertEqual(raised.exception.category, 'AGENT_STATE_INVALID')
        result = runner.execute_step(dataset_id='demo', command_id='execute', proposal_id=draft.proposal_id, confirmed=True)
        self.assertEqual(result.state, AgentState.COMPLETED)
