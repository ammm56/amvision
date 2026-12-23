using System.Collections.Generic;
using Newtonsoft.Json;

namespace Amvar.Vision
{
    /// <summary>就绪表示依赖有效，能否立即接单还取决于执行权。</summary>
    public abstract class WorkflowAdmission
    {
        [JsonProperty("ready", Required = Required.Always)]
        public bool Ready { get; set; }

        [JsonProperty("busy", Required = Required.Always)]
        public bool Busy { get; set; }

        [JsonProperty("can_accept", Required = Required.Always)]
        public bool CanAccept { get; set; }

        [JsonProperty("reason", Required = Required.AllowNull)]
        public string? Reason { get; set; }
    }

    /// <summary>当前运行实例的监听绑定。</summary>
    public sealed class WorkflowTriggerAdmission
    {
        [JsonProperty("trigger_source_id", Required = Required.Always)]
        public string TriggerSourceId { get; set; } = string.Empty;

        [JsonProperty("trigger_kind", Required = Required.Always)]
        public string TriggerKind { get; set; } = string.Empty;

        [JsonProperty("ready", Required = Required.Always)]
        public bool Ready { get; set; }
    }

    /// <summary>指定入口在当前执行组中的状态，内部入口不会因此开放外部调用。</summary>
    public class WorkflowEntryAdmission : WorkflowAdmission
    {
        [JsonProperty("bindings", Required = Required.Always)]
        public IList<WorkflowTriggerAdmission> Bindings { get; set; } = new List<WorkflowTriggerAdmission>();

        [JsonProperty("display_name", Required = Required.Always)]
        public string DisplayName { get; set; } = string.Empty;

        [JsonProperty("group_name", Required = Required.Always)]
        public string GroupName { get; set; } = string.Empty;

        [JsonProperty("allow_when_degraded", Required = Required.Always)]
        public bool AllowWhenDegraded { get; set; }

        [JsonProperty("entry_id", Required = Required.Always)]
        public string EntryId { get; set; } = string.Empty;

        [JsonProperty("kind", Required = Required.Always)]
        public string Kind { get; set; } = string.Empty;

        [JsonProperty("group_id", Required = Required.Always)]
        public string GroupId { get; set; } = string.Empty;

        [JsonProperty("required", Required = Required.Always)]
        public bool RequiredGroup { get; set; }

        [JsonProperty("worker_instance_id", Required = Required.AllowNull)]
        public string? WorkerInstanceId { get; set; }
    }

    /// <summary>同一次采样确认的运行身份。实例未就绪时仍可查询独立入口。</summary>
    public abstract class WorkflowStatusResponse : WorkflowAdmission
    {
        [JsonProperty("format_id", Required = Required.Always)]
        public string FormatId { get; set; } = string.Empty;

        [JsonProperty("project_id", Required = Required.Always)]
        public string ProjectId { get; set; } = string.Empty;

        [JsonProperty("workflow_runtime_id", Required = Required.Always)]
        public string WorkflowRuntimeId { get; set; } = string.Empty;

        [JsonProperty("workflow_app_version_id", Required = Required.AllowNull)]
        public string? WorkflowAppVersionId { get; set; }

        [JsonProperty("workflow_runtime_revision_id", Required = Required.AllowNull)]
        public string? WorkflowRuntimeRevisionId { get; set; }

        [JsonProperty("runtime_generation", Required = Required.Always)]
        public long RuntimeGeneration { get; set; }

        [JsonProperty("checked_at", Required = Required.AllowNull)]
        public string? CheckedAt { get; set; }

        [JsonProperty("runtime_ready", Required = Required.Always)]
        public bool RuntimeReady { get; set; }

        [JsonProperty("failed_groups", Required = Required.Always)]
        public IList<string> FailedGroups { get; set; } = new List<string>();
    }

    /// <summary>运行实例及所属入口的状态。</summary>
    public sealed class WorkflowRuntimeStatusResponse : WorkflowStatusResponse
    {
        [JsonProperty("entries", Required = Required.Always)]
        public IList<WorkflowEntryAdmission> Entries { get; set; } = new List<WorkflowEntryAdmission>();
    }

    /// <summary>单个入口是否可用及其实际 Worker。实例就绪另见 RuntimeReady。</summary>
    public sealed class WorkflowEntryStatusResponse : WorkflowStatusResponse
    {
        [JsonProperty("bindings", Required = Required.Always)]
        public IList<WorkflowTriggerAdmission> Bindings { get; set; } = new List<WorkflowTriggerAdmission>();

        [JsonProperty("display_name", Required = Required.Always)]
        public string DisplayName { get; set; } = string.Empty;

        [JsonProperty("group_name", Required = Required.Always)]
        public string GroupName { get; set; } = string.Empty;

        [JsonProperty("allow_when_degraded", Required = Required.Always)]
        public bool AllowWhenDegraded { get; set; }

        [JsonProperty("entry_id", Required = Required.Always)]
        public string EntryId { get; set; } = string.Empty;

        [JsonProperty("kind", Required = Required.Always)]
        public string Kind { get; set; } = string.Empty;

        [JsonProperty("group_id", Required = Required.Always)]
        public string GroupId { get; set; } = string.Empty;

        [JsonProperty("required", Required = Required.Always)]
        public bool RequiredGroup { get; set; }

        [JsonProperty("worker_instance_id", Required = Required.AllowNull)]
        public string? WorkerInstanceId { get; set; }
    }
}
