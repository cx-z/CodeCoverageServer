"""Bind diagnostic commands to the administrator's fixed deployment selection."""

from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration, SingleBuildAnalysisError
from ioscoverage.projects import ProjectRegistryError
from ioscoverage.runtime import RuntimePaths
from ioscoverage.server.deployment import ServerDeploymentConfiguration


def load_analysis_configuration(runtime_root, deployment_path=None):
    """Reject runtime/registry mismatches before a diagnostic can execute an engine."""
    try:
        deployment = (ServerDeploymentConfiguration.load(deployment_path) if deployment_path is not None
                      else ServerDeploymentConfiguration.load())
        if deployment.runtime_paths.root != RuntimePaths.from_root(runtime_root).root:
            raise ValueError("diagnostic runtime must match deployment configuration")
        configuration = AnalysisConfiguration.for_runtime_root(runtime_root, deployment.enabled_platforms)
        deployment.validate_registry(configuration.project_registry)
        return configuration
    except (ValueError, ProjectRegistryError) as error:
        raise SingleBuildAnalysisError("analysis_configuration_invalid", str(error)) from error
