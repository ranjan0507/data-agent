from typing import Any
from pydantic import Field

from backend.app.analytics.analysis_common import(
	AnalysisFunctionError,
	ColumnParameters,
	column_types,
	dataset_connection,
	json_value,
	quote_identifier,
	resolve_columns,
	validate_parameters
)
from backend.app.db.models import Dataset

class CorrelationParameters(ColumnParameters):
	columns: list[str]|None=Field(default=None,min_length=2,max_length=20)

def run(dataset:Dataset, values:dict[str,Any])->dict[str,Any]:
	params=validate_parameters(CorrelationParameters,values)
	with dataset_connection(dataset) as connection:
		available=column_types(connection)
		columns=resolve_columns(
			available,
			params.columns,
			numeric_only=True,
			default_limit=20,
			max_columns=20
		)
		if len(columns)<2:
			raise AnalysisFunctionError(
				"insufficient_columns",
				"Correlation requires at least two numeric columns."
			)
		expression=[
			f"CORR({quote_identifier(left)},{quote_identifier(right)})"
			for left in columns
			for right in columns
		]
		values=connection.execute(
			f"SELECT {', '.join(expression)} FROM _analysis_dataset"
		).fetchone()

		matrix={
			left:{
				right:json_value(values[i*len(columns)+j])
				for j,right in enumerate(columns)
			}
			for i,left in enumerate(columns)
		}
		return {
			"method":"pearson",
			"columns":columns,
			"matrix":matrix
		}

