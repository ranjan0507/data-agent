from typing import Any,Callable
from backend.app.analytics import(
	correlation,
	descriptive_statistics,
	outlier_detection
)
from backend.app.analytics.analysis_common import AnalysisFunctionError
from backend.app.db.models import Dataset

AnalysisRunner = Callable[[Dataset,dict[str,Any]],dict[str,Any]]

_ANALYSES: dict[str,AnalysisRunner]={
	"descriptive_statistics":descriptive_statistics.run,
	"correlation":correlation.run,
	"outlier_detection":outlier_detection.run,
}

def run_analysis_function(
		dataset:Dataset,
		function_name:str,
		parameters:dict[str,Any]
)->dict[str,Any]:
	runner=_ANALYSES.get(function_name)
	if runner is None:
		raise AnalysisFunctionError(
			"unsupported_function",
			"The requested analytical function is not supported."
		)
	return {
		"function":function_name,
		"result":runner(dataset,parameters)
	}