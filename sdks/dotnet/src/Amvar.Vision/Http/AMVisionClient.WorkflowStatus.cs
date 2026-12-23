using System;
using System.Net;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using Newtonsoft.Json;

namespace Amvar.Vision
{
    public sealed partial class AMVisionClient
    {
        /// <summary>查询一个运行实例的当前就绪状态，不等待恢复。</summary>
        public WorkflowRuntimeStatusResponse GetWorkflowRuntimeStatus(string projectId, string runtimeId,
            CancellationToken cancellationToken = default) =>
            GetWorkflowRuntimeStatusAsync(projectId, runtimeId, cancellationToken).GetAwaiter().GetResult();

        /// <summary>只查询一次。未就绪时返回含原因的状态。</summary>
        public Task<WorkflowRuntimeStatusResponse> GetWorkflowRuntimeStatusAsync(string projectId, string runtimeId,
            CancellationToken cancellationToken = default) =>
            ReadWorkflowStatusAsync<WorkflowRuntimeStatusResponse>(projectId, runtimeId, null, cancellationToken);

        /// <summary>查询运行版本的入口 ID。查询不会预留组的执行权。</summary>
        public WorkflowEntryStatusResponse GetWorkflowEntryStatus(string projectId, string runtimeId, string entryId,
            CancellationToken cancellationToken = default) =>
            GetWorkflowEntryStatusAsync(projectId, runtimeId, entryId, cancellationToken).GetAwaiter().GetResult();

        /// <summary>独立入口在其他必需组故障时可能仍可用。</summary>
        public Task<WorkflowEntryStatusResponse> GetWorkflowEntryStatusAsync(string projectId, string runtimeId,
            string entryId, CancellationToken cancellationToken = default) =>
            ReadWorkflowStatusAsync<WorkflowEntryStatusResponse>(projectId, runtimeId,
                RequireId(entryId, nameof(entryId)), cancellationToken);

        private async Task<T> ReadWorkflowStatusAsync<T>(string projectId, string runtimeId,
            string? entryId, CancellationToken cancellationToken) where T : WorkflowStatusResponse
        {
            projectId = RequireId(projectId, nameof(projectId));
            runtimeId = RequireId(runtimeId, nameof(runtimeId));
            var path = WorkflowApiPrefix + "/app-runtimes/" + EncodePathSegment(runtimeId)
                + (entryId == null ? "" : "/entries/" + EncodePathSegment(entryId))
                + "/status?project_id=" + Uri.EscapeDataString(projectId);
            var response = await SendAsync(HttpMethod.Get, path, content: null, cancellationToken).ConfigureAwait(false);
            if (response.StatusCode != HttpStatusCode.OK && response.StatusCode != HttpStatusCode.ServiceUnavailable)
                response.EnsureSuccessStatusCode();
            var item = JsonConvert.DeserializeObject<T>(response.Content, JsonSettings)
                ?? throw new JsonException("Missing workflow status.");
            if (item.FormatId != "amvar.workflow-status.v1" || item.ProjectId != projectId
                || item.WorkflowRuntimeId != runtimeId || item.Ready != (response.StatusCode == HttpStatusCode.OK)
                || (item.Ready && (string.IsNullOrWhiteSpace(item.CheckedAt)
                    || string.IsNullOrWhiteSpace(item.WorkflowRuntimeRevisionId)
                    || string.IsNullOrWhiteSpace(item.WorkflowAppVersionId)))
                || (item.CanAccept && !item.Ready)
                || (item is WorkflowRuntimeStatusResponse && item.Ready != item.RuntimeReady)
                || (item is WorkflowEntryStatusResponse e && (e.EntryId != entryId || (e.Busy && e.CanAccept))))
                throw new JsonException("Workflow status identity or readiness is inconsistent.");
            return item;
        }
    }
}
