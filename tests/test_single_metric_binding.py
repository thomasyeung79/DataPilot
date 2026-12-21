"""单指标输出绑定的合成数据回归。"""
import unittest
import pandas as pd
from src.semantic_v5 import EXAMPLE_SEMANTIC_JSON, parse_semantic_config, build_plan
from src.agent_semantic import build_agent_semantic
from src.analysis_contract import build_contract, validate_contract, ContractError
from src.sql_analysis import run_query

class SingleMetricBindingTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({'location':['A','A'], 'income':[100,300], 'hours':[2,10], 'month':['2026-01','2026-02']})
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON,self.frame)
        self.contract = build_contract(build_agent_semantic(self.config,'demo','按地点统计总收入',{'metric':'metric:total_income'}))

    def test_decoy_aggregation_and_false_metric_rejected(self):
        sql='SELECT location, SUM(income) AS discarded, 0 AS total_income FROM uploaded_data GROUP BY location'
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql,self.frame,self.contract)
        self.assertEqual(raised.exception.category,'CONTRACT_PROJECTION')

    def test_changed_aggregate_expression_rejected(self):
        sql='SELECT location, SUM(income)*0 AS total_income FROM uploaded_data GROUP BY location'
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql,self.frame,self.contract)
        self.assertEqual(raised.exception.category,'CONTRACT_AGGREGATION')

    def test_metric_alias_cannot_be_attached_to_group_column(self):
        sql='SELECT location AS total_income, SUM(income) AS discarded FROM uploaded_data GROUP BY location'
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql,self.frame,self.contract)
        self.assertEqual(raised.exception.category,'CONTRACT_PROJECTION')

    def test_duplicate_result_alias_rejected(self):
        sql='SELECT location AS x, SUM(income) AS x FROM uploaded_data GROUP BY location'
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql,self.frame,self.contract)
        self.assertEqual(raised.exception.category,'CONTRACT_PROJECTION')

    def test_counterexample_computes_wrong_value_in_real_executor(self):
        sql='SELECT location, SUM(income) AS discarded, 0 AS total_income FROM uploaded_data GROUP BY location'
        row=run_query(self.frame,sql).data.iloc[0]
        self.assertEqual(row['discarded'],400)
        self.assertEqual(row['total_income'],0)

    def test_single_renamed_output_remains_compatible(self):
        sql='SELECT SUM(income) AS renamed, location FROM uploaded_data GROUP BY location'
        validate_contract(sql,self.frame,self.contract)
        self.assertEqual(run_query(self.frame,sql).data.iloc[0]['renamed'],400)

    def test_legacy_single_ratio_join_remains_compatible(self):
        context=build_agent_semantic(self.config,'demo','按地点计算加权时薪',
                                     {'metric':'metric:weighted_hourly','dimension':'dimension:location'})
        contract=build_contract(context,null_rules=('ratio_denominator_zero_null',))
        sql=('SELECT t.location,t.n/d.d AS weighted_hourly '
             'FROM (SELECT location,SUM(income) AS n FROM uploaded_data GROUP BY location) t '
             'LEFT JOIN (SELECT location,SUM(hours) AS d FROM uploaded_data GROUP BY location '
             'HAVING SUM(hours) <> 0) d ON t.location=d.location')
        validate_contract(sql,self.frame,contract)
        self.assertAlmostEqual(run_query(self.frame,sql).data.iloc[0]['weighted_hourly'],400/12)
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql.replace('t.n/d.d','d.d/t.n'),self.frame,contract)
        self.assertEqual(raised.exception.category,'CONTRACT_AGGREGATION')

    def test_multi_metric_reordered_outputs_keep_bindings(self):
        names=('total_income','total_hours'); choices={'dimension':'dimension:location'}
        context=build_agent_semantic(self.config,'demo','按地点统计收入工时',choices,metric_names=names)
        contract=build_contract(context)
        sql='SELECT SUM(hours) AS total_hours, location, SUM(income) AS total_income FROM uploaded_data GROUP BY location'
        validate_contract(sql,self.frame,contract)
        result=run_query(self.frame,sql).data.iloc[0]
        self.assertEqual(result['total_income'],400)
        self.assertEqual(result['total_hours'],12)
