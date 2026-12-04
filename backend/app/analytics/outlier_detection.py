from typing import Any
from pydantic import Field

from backend.app.analytics.analysis_common import(
	AnalysisParameters,
	column_types,
	dataset_connection,
	json_value,
	quote_identifier,
	resolve_columns,
	validate_parameters
)
from backend.app.db.models import Dataset

MAX_OUTLIERS=100

class OutlierParameters(AnalysisParameters):
	columns: list[str]|None=Field(default=None,max_length=50)
	limit:int=Field(default=MAX_OUTLIERS,ge=1,le=MAX_OUTLIERS)

def run(dataset:Dataset, values:dict[str,Any])->dict[str,Any]:
	params=validate_parameters(OutlierParameters,values)
	with dataset_connection(dataset) as connection:
		available=column_types(connection)
		columns=resolve_columns(
			available,params.columns,numeric_only=True
		)
		results:dict[str,Any]={}
		for name in columns:
			column=quote_identifier(name)
			q1,q3 = connection.execute(
				f"""
				SELECT QUANTILE_CONT({columns},0.25),
						QUANTILE_CONT({columns},0.75)
				FROM _analysis_dataset
				"""
			).fetchone()
			if q1 is None or q3 is None:
				results[name]={
					"lower_fence":None,
					"upper_fence":None,
					"outlier_count":0,
					"outliers":[],
					"truncated":False
				}
				continue
			spread=q3-q1
			lower=q1-1.5*spread
			upper=q3+1.5*spread
			condition=f"({column}< ? OR {column}> ?)"
			outlier_count= connection.execute(
				f"SELECT COUNT(*) FROM _analysis_dataset WHERE {condition}",
				[lower,upper],
			).fetchone()[0]

			rows = connection.execute(
                f"""
                SELECT {column}, COUNT(*)
                FROM _analysis_dataset
                WHERE {condition}
                GROUP BY {column}
                ORDER BY {column}
                LIMIT ?
                """,
                [lower, upper, params.limit + 1],
            ).fetchall()

			results[name]={
				"lower_fence":json_value(lower),
				"upper_fence":json_value(upper),
				"outlier_count":outlier_count,
				"outliers":[
					{
						"value":json_value(value),
						"count":count
					}
					for value,count in rows[:params.limit]
				],
				"truncated":len(rows)>params.limit
			}
		return {
			"method":"iqr",
			"columns":results
		}	