using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Amvar.Vision;
using Amvar.Vision.Configuration;
using Amvar.Vision.SharedMemory;
using Amvar.Vision.TriggerSource.SharedMemory;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace Amvar.Vision.ContractTests
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            if (args.Length > 0 && args[0] == "--high-resolution-wait-diagnostic")
            {
                using var process = Process.GetCurrentProcess();
                using var waiter = new PollWaiter();
                var cpuBefore = process.TotalProcessorTime;
                var samples = new List<double>();
                for (var i = 0; i < 1000; i++)
                {
                    var timer = Stopwatch.StartNew();
                    waiter.Wait(TimeSpan.FromTicks(args.Length > 1 ? long.Parse(args[1]) : 5000));
                    samples.Add(timer.Elapsed.TotalMilliseconds);
                }
                samples.Sort();
                Console.WriteLine(JsonConvert.SerializeObject(new { process_64_bit = Environment.Is64BitProcess,
                    count = samples.Count, mean_ms = samples.Average(), p50_ms = samples[500], p99_ms = samples[990],
                    max_ms = samples.Last(), process_cpu_ms = (process.TotalProcessorTime - cpuBefore).TotalMilliseconds }));
                return 0;
            }
            if (args.Length > 0 && args[0] == "--service-status") return ProbeServiceStatus(args);
            if (args.Length > 0 && args[0] == "--workflow-status")
                return ProbeWorkflowStatus(args).GetAwaiter().GetResult();
            if (args.Length > 0 && args[0] == "--workflow-coexistence") return WorkflowCoexistenceProbe.Run(args);
            if (args.Length > 0 && args[0] == "--user-access-smoke") return UserAccessSdkProbe.Run(args);
            var probeResult = WorkflowTriggerContractProbe.TryRun(args);
            if (probeResult.HasValue)
            {
                return probeResult.Value;
            }

            try
            {
                RunAsync().GetAwaiter().GetResult();
                Console.WriteLine("Workflow App version JSON contracts passed.");
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
        }

        private static async Task<int> ProbeWorkflowStatus(string[] args)
        {
            // 仅供回环验收。临时令牌走标准输入，不进入命令行或测试输出。
            var token = Console.ReadLine() ?? throw new InvalidDataException("Missing test credential.");
            var runtimeId = args[2];
            using var client = new AMVisionClient(new AMVisionClientOptions {
                BaseApiUrl = args[1], AccessToken = token, Timeout = TimeSpan.FromSeconds(10)
            });
            var scope = client.GetWorkflowRuntimeStatus("project-1", runtimeId);
            var selected = client.GetWorkflowEntryStatus("project-1", runtimeId, "call");
            if (args[3] == "stale")
                return !scope.Ready && !selected.Ready && selected.Reason == "status_stale" ? 0 : 2;
            Assert(scope.Entries.Count == 4 && selected.Ready && scope.Ready, "runtime and entry ready");
            Assert((await client.GetWorkflowRuntimeStatusAsync("project-1", runtimeId)).Ready, "async runtime");
            Assert((await client.GetWorkflowEntryStatusAsync("project-1", runtimeId, "call")).CanAccept, "async entry");
            if (args[3] != "load") return 0;
            ServicePointManager.DefaultConnectionLimit = 128;
            foreach (var mode in new[] { "global", "runtime", "entry" })
            foreach (var count in new[] { 1, 10, 50 })
            {
                var samples = new List<double>();
                var started = Stopwatch.StartNew();
                var tasks = Enumerable.Range(0, count).Select(async i =>
                {
                    using var reader = new AMVisionClient(new AMVisionClientOptions {
                        BaseApiUrl = args[1], AccessToken = token, Timeout = TimeSpan.FromSeconds(10)
                    });
                    var times = new List<double>();
                    while (started.Elapsed.TotalSeconds < 3)
                    {
                        var watch = Stopwatch.StartNew();
                        var ok = mode == "global" ? (await reader.GetServiceStatusAsync()).Ready :
                            mode == "runtime" ? (await reader.GetWorkflowRuntimeStatusAsync("project-1", runtimeId)).Ready :
                            (await reader.GetWorkflowEntryStatusAsync("project-1", runtimeId, "call")).Ready;
                        Assert(ok, "polling readiness");
                        times.Add(watch.Elapsed.TotalMilliseconds);
                    }
                    lock (samples) samples.AddRange(times);
                }).ToArray();
                await Task.WhenAll(tasks);
                samples.Sort();
                Console.WriteLine(JsonConvert.SerializeObject(new { mode, clients = count, requests = samples.Count,
                    rate = samples.Count / started.Elapsed.TotalSeconds, p50 = samples[samples.Count / 2],
                    p99 = samples[(int)((samples.Count - 1) * .99)] }));
            }
            return 0;
        }

        private static int ProbeServiceStatus(string[] args)
        {
            try
            {
                using var client = new AMVisionClient(new AMVisionClientOptions {
                    BaseApiUrl = args[1], AccessToken = "public-status", Timeout = TimeSpan.FromSeconds(3)
                });
                var durations = new List<double>();
                var readyCount = 0;
                ServiceStatusResponse? last = null;
                for (var i = 0; i < int.Parse(args[2]); i++)
                {
                    var timer = Stopwatch.StartNew();
                    last = client.GetServiceStatus();
                    durations.Add(timer.Elapsed.TotalMilliseconds);
                    if (last.Ready) readyCount++;
                }
                durations.Sort();
                Console.WriteLine(JsonConvert.SerializeObject(new { count = durations.Count, ready_count = readyCount,
                    median_ms = durations[durations.Count / 2], p99_ms = durations[(int)((durations.Count - 1) * .99)],
                    max_ms = durations.Last(), last }));
                return readyCount == durations.Count ? 0 : 2;
            }
            catch (Exception error) { Console.Error.WriteLine(error); return 1; }
        }

        private static async Task RunAsync()
        {
            VerifyPollWaiterLifetime();
            await VerifyServiceStatusAsync().ConfigureAwait(false);
            await VerifyAnomalyInferenceAsync().ConfigureAwait(false);
            WorkflowTriggerMailboxV1Fixture.Verify();
            LocalMessageChannelV1Fixture.Verify();
            VerifyZeroMqTriggerResultFrames();
            VerifyInspectionDecisionStates();
            VerifySharedMemoryTriggerResultMaterialization();
            VerifySharedMemoryPreAcknowledgedTimings();
            VerifyPublicResultJsonFieldCasing();
            VerifyRunnerTriggerReturnTypeSymmetry();
            VerifyLocalBufferMappingCache();
            VerifyWorkflowTriggerHealthResponse();
            VerifyAutomaticConfigurationRequiresAsyncFactory();
            VerifyWorkflowAppContractV1();
            VerifyWorkflowHttpSixInputBuilder();
            VerifyWorkflowTriggerInputsBuilder();
            VerifyPointCloudRequiresExplicitBinding();
            await VerifyWorkflowRequestBuilderStreamingAsync().ConfigureAwait(false);
            await VerifyCreateSelectorAsync().ConfigureAwait(false);
            await VerifySelectVersionRequestAsync().ConfigureAwait(false);
            await VerifyVersionArchiveRestoreAsync().ConfigureAwait(false);
            await VerifyRevisionPaginationAsync().ConfigureAwait(false);
            await VerifyRuntimeAndRevisionResponsesAsync().ConfigureAwait(false);
            await VerifyRunResponseAsync().ConfigureAwait(false);
            await VerifyConflictDetailsAsync().ConfigureAwait(false);
        }

        private static void VerifyPointCloudRequiresExplicitBinding()
        {
            var runtime = new ConfiguredRuntime(new BackendConfig(),
                new WorkflowRuntimeConfig { WorkflowRuntimeId = "cloud-runtime" }, new InvokeConfig(), "fixture");
            var catalog = new WorkflowConfigurationCatalog(
                new Dictionary<string, ConfiguredRuntime> { ["cloud"] = runtime },
                new Dictionary<string, ConfiguredTriggerSource>(),
                new Dictionary<string, ConfiguredModelDeployment>());
            using var operations = new LocalSharedMemoryTriggerOperations(catalog);
            foreach (var binding in new string?[] { null, "", " " })
            {
                var request = new SharedMemoryTriggerRequest { InputBinding = binding };
                // 必须在读取配置或建立 client 之前失败，不能使用图片默认 binding。
                AssertThrows<ArgumentException>(() => operations.InvokePointCloud(
                    "cloud", new JObject(), new byte[0], request));
                AssertThrows<ArgumentException>(() => operations.InvokePointCloud(
                    "cloud", new JObject(), destination => { }, request));
                Assert(request.InputBinding == binding, "invalid cloud binding must not be replaced");
                AssertThrows<ArgumentException>(() => operations.InvokeCalibratedRaster(
                    "raster", new JObject(), new byte[0], request));
                AssertThrows<ArgumentException>(() => operations.InvokeCalibratedRaster(
                    "raster", new JObject(), destination => { }, request));
                AssertThrows<ArgumentException>(() => operations.InvokeCalibratedProfiles(
                    "profiles", new JObject(), new byte[0], request));
                AssertThrows<ArgumentException>(() => operations.InvokeCalibratedProfiles(
                    "profiles", new JObject(), destination => { }, request));
            }
        }

        private static void VerifyPollWaiterLifetime()
        {
            // 反复建立和释放计时器，不能因同步阶段结束留下原生句柄。
            using (var initial = new PollWaiter())
            {
                AssertThrows<ArgumentOutOfRangeException>(() => initial.Wait(TimeSpan.Zero));
                initial.Wait(TimeSpan.FromTicks(5000));
            }
            using var process = Process.GetCurrentProcess();
            var before = process.HandleCount;
            for (var i = 0; i < 50; i++)
            {
                using var waiter = new PollWaiter();
                AssertThrows<ArgumentOutOfRangeException>(() => waiter.Wait(TimeSpan.Zero));
                waiter.Wait(TimeSpan.FromTicks(5000));
            }
            process.Refresh();
            Assert(process.HandleCount <= before + 2, "poll timers must release native handles: " + before + " -> " + process.HandleCount);
        }

        private static async Task VerifyAnomalyInferenceAsync()
        {
            var config = new ModelDeploymentConfig
            {
                Name = "inspection", DeploymentInstanceId = "dep", TaskType = " ANOMALY ",
                GrayZoneMargin = 0.1, ScoreThreshold = 0.3
            };
            config.Validate("model_deployments[0]");
            Assert(config.TaskType == ModelTaskTypes.Anomaly && config.ScoreThreshold == null,
                "legacy anomaly configurations must ignore the generic score threshold");
            const string payload = @"{
                ""verdict"":""anomaly"",""is_anomalous"":true,""anomaly_score"":0.04,""raw_score"":-2.1,
                ""decision_threshold"":0,""pixel_threshold"":0.7,""gray_zone"":true,
                ""defect_region_count"":1,""heatmap_object_key"":""heatmap.png"",""mask_object_key"":""mask.png"",
                ""defect_regions"":[{""region_id"":1,""bbox_xyxy"":[1,2,4,5],""area_pixels"":9,
                    ""max_score"":0.9,""mean_score"":0.8,""polygon"":[[1,2],[4,2],[4,5]]}]
            }";
            var handler = new StubHandler(HttpStatusCode.OK, payload);
            using var client = CreateClient(handler);
            var request = ModelDeploymentInferenceRequest.FromUri("test.png");
            request.GrayZoneMargin = config.GrayZoneMargin;
            var result = await client.InferModelDeploymentResponseAsync(config.TaskType, "dep", request);
            Assert(handler.LastRequestPath == "http://127.0.0.1:5600/api/v1/models/anomaly/deployment-instances/dep/infer",
                "anomaly deployment inference path");
            var body = JObject.Parse(handler.LastRequestBody!);
            Assert((double?)body["gray_zone_margin"] == 0.1 && body["score_threshold"] == null, "anomaly JSON options");
            Assert(result.Verdict == "anomaly" && result.IsAnomalous == true && result.GrayZone == true
                && result.DecisionThreshold == 0 && result.PixelThreshold == 0.7 && result.AnomalyScore == 0.04
                && result.RawScore == -2.1 && result.MaskObjectKey == "mask.png" && result.HeatmapObjectKey == "heatmap.png"
                && result.DefectRegionCount == 1 && result.DefectRegions![0].Polygon[0][1] == 2,
                "anomaly decision, regions and PNG keys");

            var upload = ModelDeploymentInferenceUploadRequest.FromBytes(new byte[] { 1, 2, 3 });
            upload.ProjectId = "project";
            upload.DeploymentInstanceId = "dep";
            upload.GrayZoneMargin = 0.25;
            await client.CreateModelInferenceTaskUploadAsync(config.TaskType, upload);
            Assert(handler.LastRequestPath == "http://127.0.0.1:5600/api/v1/models/anomaly/inference-tasks"
                && handler.LastRequestBody!.Contains("gray_zone_margin") && handler.LastRequestBody.Contains("0.25")
                && !handler.LastRequestBody.Contains("score_threshold"), "anomaly multipart task options");

            request.ScoreThreshold = 0;
            AssertThrows<InvalidOperationException>(() => request.ValidateForDirectInference(config.TaskType));
            upload.GrayZoneMargin = double.NaN;
            AssertThrows<InvalidOperationException>(() => upload.ToInferenceTaskContent(config.TaskType));
            request.ScoreThreshold = null;
            request.ExtraOptions["image_threshold"] = 0.5;
            AssertThrows<InvalidOperationException>(() => request.ValidateForDirectInference(config.TaskType));
        }

        private static async Task VerifyServiceStatusAsync()
        {
            const string ready = "{\"ready\":true,\"state\":\"ready\",\"instance_id\":\"boot\",\"checked_at\":\"2026-09-18T00:00:00Z\",\"summary\":{},\"blockers\":[]}";
            var handler = new StubHandler(HttpStatusCode.OK, ready);
            using (var client = CreateClient(handler))
            {
                Assert(client.GetServiceStatus().Ready, "sync service status");
                Assert(handler.CallCount == 1, "sync must query exactly once");
                Assert((await client.GetServiceStatusAsync().ConfigureAwait(false)).Ready, "async service status");
                Assert(handler.CallCount == 2, "async must query exactly once");
                Assert(handler.LastRequestPath == "http://127.0.0.1:5600/api/v1/system/status", "service status path");
            }
            using (var client = CreateClient(handler, "http://127.0.0.1:5600/site/api/v1/"))
            {
                Assert(client.GetServiceStatus().Ready, "service status with API base URL");
                Assert(handler.LastRequestPath == "http://127.0.0.1:5600/site/api/v1/system/status", "keep proxy prefix");
            }
            const string starting = "{\"ready\":false,\"state\":\"starting\",\"instance_id\":\"boot\",\"checked_at\":null,\"summary\":null,\"blockers\":[{\"kind\":\"service\",\"code\":\"initializing\"}]}";
            handler = new StubHandler(HttpStatusCode.ServiceUnavailable, starting);
            using (var client = CreateClient(handler))
            {
                Assert(!client.GetServiceStatus().Ready, "503 is a valid not-ready result");
                Assert(handler.CallCount == 1, "503 must not retry or poll");
            }
            using (var client = CreateClient(new StubHandler(HttpStatusCode.ServiceUnavailable, "{\"error\":\"proxy down\"}")))
                AssertThrows<JsonException>(() => client.GetServiceStatus());
            using (var client = CreateClient(new StubHandler(HttpStatusCode.OK, starting)))
                AssertThrows<JsonException>(() => client.GetServiceStatus());
            using (var client = CreateClient(new StubHandler(HttpStatusCode.Unauthorized, "{}")))
                AssertThrows<AMVisionApiException>(() => client.GetServiceStatus());
            using (var client = CreateClient(new StubHandler(HttpStatusCode.Forbidden, "{}")))
                AssertThrows<AMVisionApiException>(() => client.GetServiceStatus());
        }

        private static void VerifyWorkflowTriggerHealthResponse()
        {
            const string payload = @"{
                ""trigger_source_id"":""source-health"",
                ""enabled"":true,
                ""desired_state"":""running"",
                ""observed_state"":""running"",
                ""health_summary"":{
                    ""adapter_configured"":true,
                    ""adapter_running"":true,
                    ""request_count"":17,
                    ""request_count_rollover_count"":1,
                    ""success_count"":9,
                    ""success_count_rollover_count"":2,
                    ""error_count"":8,
                    ""error_count_rollover_count"":3,
                    ""timeout_count"":5,
                    ""timeout_count_rollover_count"":4,
                    ""busy_count"":6,
                    ""capacity_reject_count"":7,
                    ""request_timeout_count"":8,
                    ""response_ack_timeout_count"":9,
                    ""cancel_count"":10,
                    ""supervisor"":{}
                }
            }";
            var response = JsonConvert.DeserializeObject<WorkflowTriggerSourceHealthResponse>(payload);
            Assert(response != null, "health response must deserialize");
            var health = response!.HealthSummary;
            Assert(health.RequestCountRolloverCount == 1, "request rollover count mismatch");
            Assert(health.SuccessCountRolloverCount == 2, "success rollover count mismatch");
            Assert(health.ErrorCountRolloverCount == 3, "error rollover count mismatch");
            Assert(health.TimeoutCountRolloverCount == 4, "timeout rollover count mismatch");
            Assert(health.BusyCount == 6, "busy count mismatch");
            Assert(health.CapacityRejectCount == 7, "capacity count mismatch");
            Assert(health.RequestTimeoutCount == 8, "request timeout count mismatch");
            Assert(health.ResponseAckTimeoutCount == 9, "ACK timeout count mismatch");
            Assert(health.CancelCount == 10, "cancel count mismatch");
        }

        private static void VerifySharedMemoryPreAcknowledgedTimings()
        {
            // 无附件结果在 Invoke 返回前已经 ACK；Dispose 不得覆盖这段诊断耗时。
            var timings = new SharedMemoryTriggerTimings { DisposeAckMs = 25.0 };
            var result = new SharedMemoryTriggerResult(
                new TriggerResult(),
                Array.Empty<PhysicalPayloadReader>(),
                Array.Empty<PublicLogicalAttachment>(),
                () => { },
                timings);
            result.Dispose();
            Assert(timings.DisposeAckMs >= 25.0, "Dispose lost the pre-return ACK timing");
            var firstDispose = timings.DisposeAckMs;
            result.Dispose();
            Assert(timings.DisposeAckMs == firstDispose, "Repeated Dispose changed ACK timing");
        }

        private static void VerifyMappedChecksum()
        {
            // 视图起点、原图偏移和尾块均不对齐，前后哨兵不能计入原图。
            var bytes = new byte[5 * 1024 * 1024 + 39];
            new Random(5120).NextBytes(bytes);
            using var arena = MemoryMappedFile.CreateNew(null, bytes.Length);
            using var view = arena.CreateViewAccessor(7, bytes.Length - 7);
            view.WriteArray(0, bytes, 7, bytes.Length - 7);
            int length = bytes.Length - 23;
            var reference = new Crc32Ieee();
            reference.Append(bytes, 18, length);
            if (LocalBufferMappingCache.ComputeMappedChecksum(view, 11, length) != reference.Value)
                throw new InvalidOperationException("Mapped image checksum mismatch.");
            try
            {
                LocalBufferMappingCache.ComputeMappedChecksum(view, 11, long.MaxValue);
                throw new InvalidOperationException("Accepted invalid mapped image range.");
            }
            catch (ArgumentOutOfRangeException)
            {
                // 先拒绝越界，再允许获取指针。
            }
        }

        private static void VerifySharedMemoryTriggerResultMaterialization()
        {
            VerifyMappedChecksum();
            var root = Path.Combine(
                Path.GetTempPath(),
                "amvision-shared-result-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(root);
            try
            {
                var content = new byte[] { 1, 2, 3, 4, 5, 6 };
                var arenaPath = Path.Combine(root, "arena.bin");
                var guardPath = Path.Combine(root, "guard.bin");
                File.WriteAllBytes(arenaPath, content);
                File.WriteAllBytes(guardPath, new byte[1]);

                var acknowledgeCount = 0;
                var readerGuard = ByteRangeGuard.AcquireReader(
                    guardPath,
                    0,
                    1,
                    Stopwatch.GetTimestamp() + Stopwatch.Frequency * 5L);
                var reader = new PhysicalPayloadReader(
                    "physical-1",
                    "application/octet-stream",
                    arenaPath,
                    0,
                    content.Length,
                    2,
                    1,
                    new[] { 1, 2, 3 },
                    "uint8",
                    "HWC",
                    "BGR24",
                    readerGuard);
                var triggerResult = new TriggerResult
                {
                    FormatId = "amvision.workflow-trigger-result.v1",
                    TriggerSourceId = "local-shared-memory-runtime-1",
                    EventId = "event-1",
                    State = "succeeded",
                    WorkflowRunId = "run-1"
                };
                var sharedResult = new SharedMemoryTriggerResult(
                    triggerResult,
                    new[] { reader },
                    new[]
                    {
                        new PublicLogicalAttachment
                        {
                            AttachmentId = "attachment-1",
                            BindingId = "image-a",
                            ItemIndex = 0,
                            PayloadId = "physical-1"
                        },
                        new PublicLogicalAttachment
                        {
                            AttachmentId = "attachment-2",
                            BindingId = "image-b",
                            ItemIndex = 0,
                            PayloadId = "physical-1"
                        }
                    },
                    () => acknowledgeCount += 1,
                    timings: null);

                var ownedResult = sharedResult.CopyResultAndRelease();
                Assert(ReferenceEquals(triggerResult, ownedResult), "shared result identity changed");
                AssertEqual(1, acknowledgeCount, "shared result ACK count");
                AssertEqual(2, ownedResult.ImageAttachments.Count, "shared attachment count");
                Assert(
                    ReferenceEquals(
                        ownedResult.ImageAttachments[0].Content,
                        ownedResult.ImageAttachments[1].Content),
                    "duplicate logical attachments must share one SDK-owned byte array");
                Assert(
                    ownedResult.ImageAttachments[0].Content.SequenceEqual(content),
                    "shared attachment content mismatch");
                AssertEqual(2, ownedResult.ImageAttachments[0].Width, "shared attachment width");
                AssertEqual(1, ownedResult.ImageAttachments[0].Height, "shared attachment height");
                AssertEqual("uint8", ownedResult.ImageAttachments[0].DType, "shared attachment dtype");
                AssertEqual("HWC", ownedResult.ImageAttachments[0].Layout, "shared attachment layout");
                AssertEqual("BGR24", ownedResult.ImageAttachments[0].PixelFormat, "shared attachment pixel format");
                sharedResult.Dispose();
                AssertEqual(1, acknowledgeCount, "shared result repeated Dispose ACK count");
                using (var reacquired = ByteRangeGuard.TryAcquire(guardPath, 0, 1))
                {
                    Assert(reacquired != null, "shared result reader guard was not released");
                }

                var callJson = JObject.Parse(JsonConvert.SerializeObject(
                    AMVisionCallResult<TriggerResult>.FromData(ownedResult)));
                var data = callJson["data"] as JObject;
                Assert(data != null, "unified TriggerResult data is missing");
                AssertEqual(
                    "amvision.workflow-trigger-result.v1",
                    data!["format_id"]?.Value<string>(),
                    "unified TriggerResult format_id");
                Assert(callJson["Data"] == null, "call result must not expose PascalCase Data");
                Assert(data["Result"] == null, "unified TriggerResult must not contain Result wrapper");
                Assert(data["Attachments"] == null, "unified TriggerResult must not expose lease attachments");
                Assert(data["Timings"] == null, "unified TriggerResult must not expose local timings");

                VerifySharedMemoryAttachmentCopyDeduplicates(
                    arenaPath,
                    guardPath,
                    content);
                VerifySharedMemoryMaterializationFailureReleasesResources(root, guardPath);
            }
            finally
            {
                Directory.Delete(root, true);
            }
        }

        private static void VerifyPublicResultJsonFieldCasing()
        {
            var successJson = JToken.Parse(JsonConvert.SerializeObject(
                AMVisionCallResult<TriggerResult>.FromData(new TriggerResult
                {
                    FormatId = "amvision.workflow-trigger-result.v1",
                    State = "succeeded"
                })));
            AssertPublicJsonKeysAreLowercase(successJson, "success");
            Assert(successJson["data"] != null, "success data field is missing");
            Assert(successJson["httpresponse"]?.Type == JTokenType.Null, "success httpresponse must be null");
            Assert(successJson["exception"]?.Type == JTokenType.Null, "success exception must be null");

            var response = AMVisionApiResponse.Create(
                HttpStatusCode.BadRequest,
                "{\"error\":{\"code\":\"invalid_request\",\"message\":\"invalid\",\"details\":{}}}",
                "POST",
                "/api/v1/workflows/runtime/app-result");
            var httpJson = JToken.Parse(JsonConvert.SerializeObject(
                AMVisionCallResult<TriggerResult>.FromHttpResponse(response)));
            AssertPublicJsonKeysAreLowercase(httpJson, "httpresponse");
            AssertEqual(
                400,
                httpJson["httpresponse"]?["statuscode"]?.Value<int>(),
                "HTTP response statuscode");
            Assert(
                httpJson["httpresponse"]?["StatusCode"] == null,
                "HTTP response must not expose PascalCase StatusCode");

            var exceptionJson = JToken.Parse(JsonConvert.SerializeObject(
                AMVisionCallResult<TriggerResult>.FromException(
                    new AMVisionTransportException(
                        "connection failed",
                        HttpMethod.Post,
                        "/api/v1/workflows/runtime/app-result",
                        new InvalidOperationException("socket closed")))));
            AssertPublicJsonKeysAreLowercase(exceptionJson, "exception");
            AssertEqual(
                "POST",
                exceptionJson["exception"]?["httpmethod"]?.Value<string>(),
                "exception httpmethod");
            AssertEqual(
                "socket closed",
                exceptionJson["exception"]?["innerexception"]?["message"]?.Value<string>(),
                "inner exception message");

            var flowJson = JToken.Parse(JsonConvert.SerializeObject(
                new Amvar.Vision.Configuration.RuntimeFlowCheckResult
                {
                    AppResult = new WorkflowAppResultResponse(new JObject
                    {
                        ["format_id"] = "amvision.workflow-app-result.v1",
                        ["workflow_run_id"] = "workflow-run-test",
                        ["state"] = "succeeded",
                        ["results"] = new JObject
                        {
                            ["inspection"] = new JObject { ["passed"] = true }
                        },
                        ["error"] = JValue.CreateNull()
                    })
                }));
            AssertPublicJsonKeysAreLowercase(flowJson, "runtime flow");
            Assert(flowJson["runtime_health"] != null, "runtime_health is missing");
            Assert(
                flowJson["app_result"]?["workflow_run_id"]?.Value<string>() == "workflow-run-test",
                "app_result workflow_run_id is missing");
            Assert(
                flowJson["app_result"]?["results"]?["inspection"]?["passed"]?.Value<bool>() == true,
                "app_result results are missing");

            AssertThrows<JsonException>(() => new WorkflowAppResultResponse(new JObject
            {
                ["format_id"] = "amvision.workflow-app-result.v1",
                ["workflow_run_id"] = "workflow-run-empty-error",
                ["state"] = "succeeded",
                ["results"] = new JObject(),
                ["error"] = new JObject()
            }));
            AssertThrows<JsonException>(() => new WorkflowAppResultResponse(new JObject
            {
                ["format_id"] = "amvision.workflow-app-result.v1",
                ["workflow_run_id"] = "workflow-run-missing-error",
                ["state"] = "failed",
                ["results"] = new JObject(),
                ["error"] = JValue.CreateNull()
            }));
            AssertThrows<JsonException>(() => new WorkflowAppResultResponse(new JObject
            {
                ["format_id"] = "amvision.workflow-app-result.v1",
                ["workflow_run_id"] = "workflow-run-partial-result",
                ["state"] = "failed",
                ["results"] = new JObject { ["inspection"] = new JObject() },
                ["error"] = new JObject
                {
                    ["code"] = "workflow_failed",
                    ["message"] = "failed",
                    ["details"] = new JObject()
                }
            }));
        }

        private static void AssertPublicJsonKeysAreLowercase(JToken token, string path)
        {
            if (token is JObject jsonObject)
            {
                foreach (var property in jsonObject.Properties())
                {
                    Assert(
                        property.Name.All(character => !char.IsUpper(character)),
                        path + " contains mixed-case JSON field: " + property.Name);
                    AssertPublicJsonKeysAreLowercase(
                        property.Value,
                        path + "." + property.Name);
                }

                return;
            }

            if (token is JArray jsonArray)
            {
                for (var index = 0; index < jsonArray.Count; index++)
                {
                    AssertPublicJsonKeysAreLowercase(
                        jsonArray[index],
                        path + "[" + index + "]");
                }
            }
        }

        private static void VerifySharedMemoryAttachmentCopyDeduplicates(
            string arenaPath,
            string guardPath,
            byte[] expectedContent)
        {
            var acknowledgeCount = 0;
            var readerGuard = ByteRangeGuard.AcquireReader(
                guardPath,
                0,
                1,
                Stopwatch.GetTimestamp() + Stopwatch.Frequency * 5L);
            var reader = new PhysicalPayloadReader(
                "copy-physical",
                "application/octet-stream",
                arenaPath,
                0,
                expectedContent.Length,
                null,
                null,
                Array.Empty<int>(),
                null,
                null,
                null,
                readerGuard);
            var sharedResult = new SharedMemoryTriggerResult(
                new TriggerResult
                {
                    FormatId = "amvision.workflow-trigger-result.v1",
                    State = "succeeded"
                },
                new[] { reader },
                new[]
                {
                    new PublicLogicalAttachment
                    {
                        AttachmentId = "copy-attachment-1",
                        BindingId = "image-a",
                        ItemIndex = 0,
                        PayloadId = "copy-physical"
                    },
                    new PublicLogicalAttachment
                    {
                        AttachmentId = "copy-attachment-2",
                        BindingId = "image-b",
                        ItemIndex = 0,
                        PayloadId = "copy-physical"
                    }
                },
                () => acknowledgeCount += 1,
                timings: null);

            var copies = sharedResult.CopyAttachmentsAndRelease();
            AssertEqual(2, copies.Count, "low-level copied attachment count");
            Assert(
                ReferenceEquals(
                    copies["copy-attachment-1"],
                    copies["copy-attachment-2"]),
                "low-level duplicate attachments must share one copied byte array");
            Assert(
                copies["copy-attachment-1"].SequenceEqual(expectedContent),
                "low-level copied attachment content mismatch");
            AssertEqual(1, acknowledgeCount, "low-level copied attachment ACK count");
            using (var reacquired = ByteRangeGuard.TryAcquire(guardPath, 0, 1))
            {
                Assert(reacquired != null, "low-level copied attachment guard was not released");
            }
        }

        private static void VerifySharedMemoryMaterializationFailureReleasesResources(
            string root,
            string guardPath)
        {
            var acknowledgeCount = 0;
            var readerGuard = ByteRangeGuard.AcquireReader(
                guardPath,
                0,
                1,
                Stopwatch.GetTimestamp() + Stopwatch.Frequency * 5L);
            var reader = new PhysicalPayloadReader(
                "missing-physical",
                "application/octet-stream",
                Path.Combine(root, "missing.bin"),
                0,
                1,
                null,
                null,
                Array.Empty<int>(),
                null,
                null,
                null,
                readerGuard);
            var sharedResult = new SharedMemoryTriggerResult(
                new TriggerResult
                {
                    FormatId = "amvision.workflow-trigger-result.v1",
                    State = "succeeded"
                },
                new[] { reader },
                new[]
                {
                    new PublicLogicalAttachment
                    {
                        AttachmentId = "missing-attachment",
                        BindingId = "image",
                        ItemIndex = 0,
                        PayloadId = "missing-physical"
                    }
                },
                () => acknowledgeCount += 1,
                timings: null);

            try
            {
                sharedResult.CopyResultAndRelease();
                throw new InvalidOperationException("missing shared attachment must fail");
            }
            catch (FileNotFoundException)
            {
            }

            AssertEqual(1, acknowledgeCount, "failed materialization ACK count");
            using (var reacquired = ByteRangeGuard.TryAcquire(guardPath, 0, 1))
            {
                Assert(reacquired != null, "failed materialization reader guard was not released");
            }
        }

        private static void VerifyRunnerTriggerReturnTypeSymmetry()
        {
            var methods = typeof(AMVisionOperationRunner).GetMethods();
            var sharedMemoryMethods = methods
                .Where(method => method.Name.StartsWith("InvokeSharedMemory", StringComparison.Ordinal))
                .ToArray();
            var zeroMqMethods = methods
                .Where(method => method.Name.StartsWith("InvokeZeroMq", StringComparison.Ordinal))
                .ToArray();
            Assert(sharedMemoryMethods.Length > 0, "shared-memory Runner methods are missing");
            Assert(zeroMqMethods.Length > 0, "ZeroMQ Runner methods are missing");
            foreach (var method in sharedMemoryMethods.Concat(zeroMqMethods))
            {
                AssertEqual(
                    typeof(TriggerResult),
                    method.ReturnType,
                    method.Name + " return type");
            }
        }

        private static void VerifyAutomaticConfigurationRequiresAsyncFactory()
        {
            var root = Path.Combine(
                Path.GetTempPath(),
                "amvision-sdk-bootstrap-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(root);
            try
            {
                File.WriteAllText(
                    Path.Combine(root, "sdk-bootstrap.json"),
                    @"{
                        ""format_id"":""amvision.sdk-bootstrap.v1"",
                        ""backend"":{
                            ""base_api_url"":""http://127.0.0.1:5600"",
                            ""configuration_path"":""/api/v1/projects/project-1/sdk-config-packages/current"",
                            ""access_token"":""token"",
                            ""http_timeout_seconds"":10
                        },
                        ""configuration_sync"":{
                            ""enabled"":true,
                            ""use_last_known_good"":true
                        }
                    }",
                    Encoding.UTF8);
                try
                {
                    AMVisionClient.CreateFromConfigDirectory(root);
                }
                catch (InvalidOperationException error)
                {
                    Assert(
                        error.Message.Contains("CreateFromConfigDirectoryAsync"),
                        "automatic configuration sync must require the async factory");
                    return;
                }

                throw new InvalidOperationException(
                    "Automatic configuration sync was silently ignored by the synchronous factory.");
            }
            finally
            {
                Directory.Delete(root, true);
            }
        }

        private static void VerifyWorkflowAppContractV1()
        {
            var current = JsonConvert.DeserializeObject<WorkflowAppContract>(@"{
                ""format_id"":""amvision.workflow-app-contract.v1"",
                ""application_id"":""current-app"",
                ""inputs"":[{
                    ""binding_id"":""request_file"",
                    ""payload_type_id"":""file-ref.v1"",
                    ""required"":true,
                    ""payload_schema"":{""type"":""object""},
                    ""request_schema"":{},
                    ""allowed_media_types"":[""application/json""],
                    ""max_file_bytes"":1024,
                    ""max_files"":1,
                    ""transports"":[""json-reference"",""multipart-upload""]
                }],
                ""outputs"":[]
            }");
            Assert(current != null, "v1 App Contract must deserialize");
            current!.Validate("current");
            AssertEqual(1024L, current.Inputs[0].MaxFileBytes, "v1 max file bytes");
        }

        private static async Task VerifyWorkflowRequestBuilderStreamingAsync()
        {
            var contract = JsonConvert.DeserializeObject<WorkflowAppContract>(@"{
                ""format_id"":""amvision.workflow-app-contract.v1"",
                ""application_id"":""stream-app"",
                ""inputs"":[{
                    ""binding_id"":""request_file"",
                    ""payload_type_id"":""file-ref.v1"",
                    ""required"":true,
                    ""payload_schema"":{""type"":""object""},
                    ""allowed_media_types"":[""application/json""],
                    ""max_file_bytes"":1024,
                    ""max_files"":1,
                    ""transports"":[""multipart-upload""]
                },{
                    ""binding_id"":""request_json"",
                    ""payload_type_id"":""value.v1"",
                    ""required"":false,
                    ""payload_schema"":{""type"":""object""},
                    ""max_inline_bytes"":24,
                    ""transports"":[""json""]
                }],
                ""outputs"":[]
            }")!;
            TrackingMemoryStream? openedStream = null;
            var request = new WorkflowRequestBuilder(contract)
                .AddFile(
                    "request_file",
                    () => openedStream = new TrackingMemoryStream(Encoding.UTF8.GetBytes("{\"ok\":true}")),
                    "request.json",
                    "application/json",
                    contentLength: 11)
                .Build();

            using (var content = request.ToMultipartContent())
            {
                Assert(openedStream != null, "stream factory must run when HTTP content is created");
                AssertEqual(0L, openedStream!.Position, "stream must not be copied while building multipart content");
                var bytes = await content.ReadAsByteArrayAsync().ConfigureAwait(false);
                Assert(bytes.Length > 11, "multipart body must contain streamed file content");
                AssertEqual(openedStream.Length, openedStream.Position, "HTTP serialization must consume the source stream");
            }
            Assert(openedStream!.Disposed, "disposing multipart content must close the upload stream");

            try
            {
                new WorkflowRequestBuilder(contract)
                    .AddFile(
                        "request_file",
                        () => new MemoryStream(new byte[2048]),
                        "oversize.json",
                        "application/json",
                        2048);
                throw new InvalidOperationException("contract file limit must reject oversized input");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("exceeds"), "oversized file rejection must be explicit");
            }

            try
            {
                new WorkflowRequestBuilder(contract)
                    .AddJson("request_json", new string('x', 64));
                throw new InvalidOperationException("contract inline limit must reject oversized input");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("exceeds"), "oversized inline rejection must be explicit");
            }

            try
            {
                new WorkflowRequestBuilder(contract)
                    .AddFile(
                        "request_file",
                        () => new MemoryStream(new byte[11]),
                        "first.json",
                        "application/json",
                        11)
                    .AddFile(
                        "request_file",
                        () => new MemoryStream(new byte[11]),
                        "second.json",
                        "application/json",
                        11);
                throw new InvalidOperationException("duplicate single-file binding must be rejected");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("already supplied"), "duplicate binding rejection must be explicit");
            }

            var changedLengthRequest = new WorkflowRequestBuilder(contract)
                .AddFile(
                    "request_file",
                    () => new MemoryStream(new byte[12]),
                    "changed.json",
                    "application/json",
                    11)
                .Build();
            try
            {
                using var content = changedLengthRequest.ToMultipartContent();
                throw new InvalidOperationException("changed stream length must be rejected before sending");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("length changed"), "changed stream length rejection must be explicit");
            }
        }

        private static void VerifyWorkflowHttpSixInputBuilder()
        {
            var contract = BuildSixInputContract();
            var emptyRequest = new WorkflowRequestBuilder(contract).BuildJson();
            AssertEqual(0, emptyRequest.InputBindings.Count, "optional HTTP input count");

            var imageOnlyRequest = new WorkflowRequestBuilder(contract)
                .AddImageBase64(
                    "request_image_base64",
                    new byte[] { 1, 2, 3 },
                    "image/png")
                .BuildJson();
            AssertEqual(1, imageOnlyRequest.InputBindings.Count, "image-only input count");

            var imageJsonRequest = new WorkflowRequestBuilder(contract)
                .AddImageBase64(
                    "request_image_base64",
                    new byte[] { 1, 2, 3 },
                    "image/png")
                .AddJson("request_json", new { batch_id = "batch-common" })
                .BuildJson();
            AssertEqual(2, imageJsonRequest.InputBindings.Count, "image and JSON input count");

            var imageReference = new Dictionary<string, object?>
            {
                ["transport_kind"] = "storage",
                ["object_key"] = "projects/project-1/inputs/image.png",
                ["media_type"] = "image/png"
            };
            var fileReference = new Dictionary<string, object?>
            {
                ["transport_kind"] = "storage",
                ["storage_ref"] = "object-store",
                ["object_key"] = "projects/project-1/inputs/request.json",
                ["file_name"] = "request.json",
                ["media_type"] = "application/json",
                ["content_length"] = 11,
                ["checksum_algorithm"] = "sha256",
                ["checksum"] = new string('a', 64),
                ["immutable_version"] = "sha256:" + new string('a', 64)
            };
            var jsonRequest = new WorkflowRequestBuilder(contract)
                .AddImageReference("request_image_ref", imageReference)
                .AddImageBase64("request_image_base64", new byte[] { 1, 2, 3 }, "image/png")
                .AddJson("request_json", new { batch_id = "batch-1", threshold = 0.5 })
                .AddText("request_text", "line-1")
                .AddFileReference("request_file", fileReference)
                .AddFileReferences("request_files", new object[] { fileReference, fileReference })
                .WithTimeoutSeconds(30)
                .BuildJson();
            AssertEqual(6, jsonRequest.InputBindings.Count, "HTTP JSON builder input count");
            Assert(jsonRequest.ToJson().Contains("request_image_base64"), "HTTP JSON must include Base64 input");

            var multipartRequest = new WorkflowRequestBuilder(contract)
                .AddImage(
                    "request_image_ref",
                    WorkflowUploadFile.FromStreamFactory(
                        () => new MemoryStream(new byte[] { 1, 2, 3 }),
                        "image.png",
                        "image/png",
                        3))
                .AddImageBase64("request_image_base64", new byte[] { 1, 2, 3 }, "image/png")
                .AddJson("request_json", new { batch_id = "batch-2" })
                .AddText("request_text", "line-2")
                .AddFile(
                    "request_file",
                    WorkflowUploadFile.FromStreamFactory(
                        () => new MemoryStream(Encoding.UTF8.GetBytes("{}")),
                        "request.json",
                        "application/json",
                        2))
                .AddFiles(
                    "request_files",
                    new[]
                    {
                        WorkflowUploadFile.FromStreamFactory(
                            () => new MemoryStream(Encoding.UTF8.GetBytes("a")),
                            "a.txt",
                            "text/plain",
                            1),
                        WorkflowUploadFile.FromStreamFactory(
                            () => new MemoryStream(Encoding.UTF8.GetBytes("b")),
                            "b.txt",
                            "text/plain",
                            1)
                    })
                .BuildMultipart();
            AssertEqual(4, multipartRequest.Files.Count, "HTTP multipart ordered file part count");
            AssertEqual(3, multipartRequest.InputBindings.Count, "HTTP multipart inline input count");

            try
            {
                new WorkflowRequestBuilder(contract)
                    .AddFile(
                        "request_file",
                        () => new MemoryStream(new byte[] { 1 }),
                        "a.txt",
                        "text/plain",
                        1)
                    .BuildJson();
                throw new InvalidOperationException("BuildJson must reject multipart uploads");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("BuildMultipart"), "HTTP build mode rejection must be explicit");
            }
        }

        private static void VerifyWorkflowTriggerInputsBuilder()
        {
            var contract = BuildSixInputContract();
            var inputs = new WorkflowTriggerInputsBuilder(
                    contract,
                    new Dictionary<string, string>
                    {
                        ["request_json"] = "payload.request_json",
                        ["request_text"] = "payload.parameters.request_text"
                    })
                .AddJson("request_json", new { batch_id = "trigger-batch", threshold = 0.7 })
                .AddText("request_text", "station-a")
                .Build();
            Assert(inputs.Payload.ContainsKey("request_json"), "Trigger JSON payload path missing");
            Assert(inputs.Payload.ContainsKey("parameters"), "Trigger nested text payload path missing");

            try
            {
                new WorkflowTriggerInputsBuilder(
                        contract,
                        new Dictionary<string, string>
                        {
                            ["request_file"] = "payload.request_file"
                        })
                    .AddJson("request_file", new { object_key = "not-allowed" });
                throw new InvalidOperationException("Trigger Builder must reject file-ref as JSON");
            }
            catch (InvalidOperationException error)
            {
                Assert(error.Message.Contains("payload type mismatch"), "Trigger type rejection must be explicit");
            }
        }

        private static WorkflowAppContract BuildSixInputContract()
        {
            var contract = JsonConvert.DeserializeObject<WorkflowAppContract>(@"{
                ""format_id"":""amvision.workflow-app-contract.v1"",
                ""application_id"":""six-input-app"",
                ""inputs"":[
                    {""binding_id"":""request_image_ref"",""payload_type_id"":""image-ref.v1"",""payload_schema"":{},""allowed_media_types"":[""image/*""],""max_inline_bytes"":1048576,""max_file_bytes"":1048576,""max_files"":1,""transports"":[""json-reference"",""multipart-upload""]},
                    {""binding_id"":""request_image_base64"",""payload_type_id"":""image-base64.v1"",""payload_schema"":{},""allowed_media_types"":[""image/*""],""max_inline_bytes"":1048576,""transports"":[""json""]},
                    {""binding_id"":""request_json"",""payload_type_id"":""value.v1"",""payload_schema"":{},""max_inline_bytes"":1048576,""transports"":[""json""]},
                    {""binding_id"":""request_text"",""payload_type_id"":""text.v1"",""payload_schema"":{},""allowed_media_types"":[""text/*""],""max_inline_bytes"":1048576,""transports"":[""json""],""charset"":""utf-8""},
                    {""binding_id"":""request_file"",""payload_type_id"":""file-ref.v1"",""payload_schema"":{},""allowed_media_types"":[""application/json"",""text/plain""],""max_inline_bytes"":1048576,""max_file_bytes"":1048576,""max_files"":1,""transports"":[""json-reference"",""multipart-upload""]},
                    {""binding_id"":""request_files"",""payload_type_id"":""file-refs.v1"",""payload_schema"":{},""allowed_media_types"":[""application/json"",""text/plain""],""max_inline_bytes"":1048576,""max_file_bytes"":1048576,""max_files"":4,""transports"":[""json-reference"",""multipart-upload""]}
                ],
                ""outputs"":[]
            }");
            Assert(contract != null, "six-input App Contract must deserialize");
            contract!.Validate("sixInputContract");
            return contract;
        }

        private static void VerifyZeroMqTriggerResultFrames()
        {
            const string manifest = @"{
                ""format_id"":""amvision.workflow-trigger-result.v1"",
                ""trigger_source_id"":""trigger-source-1"",
                ""event_id"":""event-1"",
                ""state"":""succeeded"",
                ""response_payload"":{
                    ""results"":{""ok"":true},
                    ""attachments"":[
                        {""attachment_id"":""a-1"",""binding_id"":""image-a"",""item_index"":0,""payload_id"":""p-1""},
                        {""attachment_id"":""a-2"",""binding_id"":""image-b"",""item_index"":0,""payload_id"":""p-1""}
                    ],
                    ""payloads"":[{
                        ""payload_id"":""p-1"",
                        ""delivery_kind"":""zeromq-frame"",
                        ""frame_index"":1,
                        ""media_type"":""image/png"",
                        ""content_length"":12,
                        ""checksum_algorithm"":""crc32"",
                        ""checksum"":""1223ff19"",
                        ""shape"":[]
                    }]
                }
            }";
            var content = Encoding.ASCII.GetBytes("result-image");
            var result = AMVisionTriggerClient.ParseReply(new[]
            {
                Encoding.UTF8.GetBytes(manifest),
                content
            });

            AssertEqual(2, result.ImageAttachments.Count, "ZeroMQ logical attachment count");
            AssertEqual("image-a", result.ImageAttachments[0].BindingId, "first binding id");
            AssertEqual("image/png", result.ImageAttachments[0].MediaType, "image media type");
            Assert(
                ReferenceEquals(result.ImageAttachments[0].Content, result.ImageAttachments[1].Content),
                "duplicate logical attachments must share one physical byte[]");
            AssertEqual("result-image", Encoding.ASCII.GetString(result.ImageAttachments[0].Content), "image bytes");

            var failed = AMVisionTriggerClient.ParseReply(new[]
            {
                Encoding.UTF8.GetBytes(@"{
                    ""format_id"":""amvision.workflow-trigger-result.v1"",
                    ""trigger_source_id"":""trigger-source-1"",
                    ""event_id"":""event-error"",
                    ""state"":""failed"",
                    ""error"":{""code"":""invalid_request"",""message"":""bad envelope"",""details"":{}},
                    ""metadata"":{}
                }")
            });
            AssertEqual("failed", failed.State, "unified failed result state");
            AssertEqual("invalid_request", failed.Error?.Code, "unified failed result code");
        }

        private static void VerifyInspectionDecisionStates()
        {
            foreach (var state in new[] { "ok", "ng", "invalid" })
            {
                var record = new JObject {
                    ["format_id"] = "amvision.result-record.v1",
                    ["state"] = state,
                    ["passed"] = state == "ok",
                    ["reason"] = state == "invalid" ? new JValue("missing_surface") : JValue.CreateNull(),
                    ["metrics"] = new JObject {
                        ["value"] = state == "invalid" ? JValue.CreateNull() : new JValue(1.000000001),
                        ["unit"] = "millimeter"
                    }
                };
                var envelope = new JObject {
                    ["format_id"] = "amvision.workflow-trigger-result.v1",
                    ["trigger_source_id"] = "inspection-test",
                    ["event_id"] = state,
                    ["state"] = "succeeded",
                    ["response_payload"] = new JObject { ["results"] = record }
                };
                var result = AMVisionTriggerClient.ParseReply(new[] {
                    Encoding.UTF8.GetBytes(envelope.ToString(Formatting.None))
                });
                AssertEqual("succeeded", result.State, "measurement validity is not execution failure");
                var actual = result.ResponsePayload["results"];
                Assert(JToken.DeepEquals(record, actual), "inspection payload changed: expected=" + record.ToString(Formatting.None) + "; actual=" + actual.ToString(Formatting.None));
                AssertEqual(state == "ok", actual.Value<bool>("passed"), "only OK may release");
                var roundtrip = JsonConvert.DeserializeObject<TriggerResult>(JsonConvert.SerializeObject(result));
                Assert(JToken.DeepEquals(actual, roundtrip!.ResponsePayload["results"]), "inspection roundtrip changed");
            }
        }

        private static void VerifyLocalBufferMappingCache()
        {
            var root = Path.Combine(
                Path.GetTempPath(),
                "amvision-local-buffer-cache-" + Guid.NewGuid().ToString("N"));
            var localBufferRoot = Path.Combine(root, "local-buffer");
            Directory.CreateDirectory(localBufferRoot);
            var arenaPath = Path.Combine(localBufferRoot, "images.mmap");
            var allocatorPath = Path.Combine(localBufferRoot, "state.mmap");
            var guardPath = Path.Combine(localBufferRoot, "access.guard");
            const long arenaSize = 4 * 1024 * 1024;
            using (var file = new FileStream(arenaPath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.ReadWrite))
            {
                file.SetLength(arenaSize);
            }
            var brokerEpoch = CreateArenaMetadata(allocatorPath, arenaSize);
            using (var guard = new FileStream(guardPath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.ReadWrite))
            {
                guard.SetLength(25);
            }
            var options = new SharedMemoryTriggerClientOptions
            {
                BuffersRoot = root,
                TriggerSourceId = "trigger-source-1",
                RouteGeneration = 1
            };

            try
            {
                using (var cache = new LocalBufferMappingCache(options))
                {
                    var allocation = CreateAllocation(brokerEpoch, "buffer-0", 0, 0, 512 * 1024);
                    var mismatchedLayout = CreateAllocation(
                        brokerEpoch,
                        "buffer-layout-mismatch",
                        0,
                        0,
                        512 * 1024);
                    mismatchedLayout.LayoutFingerprint = new string('f', 64);
                    try
                    {
                        cache.Acquire(mismatchedLayout).Dispose();
                        throw new InvalidOperationException(
                            "LocalBuffer mapping accepted a mismatched layout fingerprint.");
                    }
                    catch (SharedMemoryTriggerException error)
                    {
                        AssertEqual("protocol_error", error.ErrorCode, "layout mismatch error code");
                    }

                    using (var first = cache.Acquire(allocation))
                    using (var second = cache.Acquire(allocation))
                    {
                        Assert(
                            ReferenceEquals(first.View, second.View),
                            "same physical allocation must reuse one mmap view");
                    }

                    using (var slotZero = cache.Acquire(
                        CreateAllocation(brokerEpoch, "buffer-0", 0, 0, 512 * 1024)))
                    using (var slotOne = cache.Acquire(
                        CreateAllocation(brokerEpoch, "buffer-1", 1, 1024 * 1024, 512 * 1024)))
                    using (var slotZeroAgain = cache.Acquire(
                        CreateAllocation(brokerEpoch, "buffer-0", 0, 0, 512 * 1024)))
                    {
                        Assert(
                            ReferenceEquals(slotZero.View, slotZeroAgain.View),
                            "all dynamic extents must reuse the single fixed arena view");
                        Assert(
                            ReferenceEquals(slotZero.View, slotOne.View),
                            "different extents must not create per-image mmap views");
                        slotOne.View.Write(slotOne.Offset, (byte)23);
                        AssertEqual((byte)23, slotOne.View.ReadByte(slotOne.Offset), "extent offset access");
                    }
                }

                var deferredCache = new LocalBufferMappingCache(options);
                var active = deferredCache.Acquire(
                    CreateAllocation(brokerEpoch, "buffer-1", 1, 1024 * 1024, 512 * 1024));
                deferredCache.Dispose();
                active.View.Write(active.Offset, (byte)31);
                AssertEqual((byte)31, active.View.ReadByte(active.Offset), "active mapping survives cache dispose request");
                active.Dispose();
                try
                {
                    deferredCache.Acquire(
                        CreateAllocation(brokerEpoch, "buffer-1", 1, 1024 * 1024, 512 * 1024));
                    throw new InvalidOperationException("disposed mapping cache must reject acquire");
                }
                catch (ObjectDisposedException)
                {
                }
            }
            finally
            {
                Directory.Delete(root, recursive: true);
            }
        }

        private static WorkflowTriggerAllocation CreateAllocation(
            string brokerEpoch,
            string bufferId,
            int descriptorIndex,
            long offset,
            long size)
        {
            return new WorkflowTriggerAllocation
            {
                FormatId = "amvision.workflow-trigger-allocation.v1",
                ArenaId = "local-buffer-main",
                LeaseId = "lease-1",
                BufferId = bufferId,
                DescriptorIndex = descriptorIndex,
                DescriptorGeneration = 1,
                BrokerEpoch = brokerEpoch,
                LayoutFingerprint = new string('0', 64),
                Offset = offset,
                ContentLength = size,
                AllocationCapacityBytes = 1024 * 1024
            };
        }

        private static string CreateArenaMetadata(string path, long arenaSize)
        {
            var epoch = new byte[16];
            for (var index = 0; index < epoch.Length; index++)
            {
                epoch[index] = checked((byte)(index + 1));
            }

            using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.ReadWrite))
            using (var writer = new BinaryWriter(file, Encoding.UTF8, leaveOpen: false))
            {
                file.SetLength(256 + 4 * 256);
                writer.Write(Encoding.ASCII.GetBytes("AMVLBA01"));
                writer.Write(1U);
                writer.Write(256U);
                writer.Write(256U);
                writer.Write(4U);
                writer.Write(4U);
                writer.Write(6U);
                writer.Write(checked((ulong)arenaSize));
                writer.Write(1024UL * 1024UL);
                writer.Write(4UL * 1024UL * 1024UL);
                writer.Write(0UL);
                writer.Write(epoch);
                writer.Write(new byte[32]);
                writer.Write(1UL);
                WriteArenaDescriptor(writer, 0, 0, 512 * 1024);
                WriteArenaDescriptor(writer, 1, 1024 * 1024, 512 * 1024);
            }

            var builder = new StringBuilder(32);
            foreach (var item in epoch)
            {
                builder.Append(item.ToString("x2"));
            }
            return builder.ToString();
        }

        private static void WriteArenaDescriptor(
            BinaryWriter writer,
            int descriptorIndex,
            long offset,
            long contentLength)
        {
            writer.BaseStream.Position = 256 + descriptorIndex * 256;
            writer.Write(1U);
            writer.Write(0U);
            writer.Write(1UL);
            writer.Write(new byte[16]);
            writer.Write(new byte[16]);
            writer.Write(checked((ulong)offset));
            writer.Write(1024UL * 1024UL);
            writer.Write(checked((ulong)contentLength));
            writer.Write(ulong.MaxValue >> 1);
            writer.Write(0UL);
            writer.Write(20U);
            writer.Write(0U);
            writer.Write(1UL);
        }

        private static async Task VerifyCreateSelectorAsync()
        {
            var invalidHandler = new StubHandler(HttpStatusCode.OK, "{}");
            using (var invalidClient = CreateClient(invalidHandler))
            {
                await AssertThrowsAsync<ArgumentException>(() => invalidClient.CreateWorkflowAppRuntimeAsync(
                    new WorkflowAppRuntimeCreateRequest())).ConfigureAwait(false);

                await AssertThrowsAsync<ArgumentException>(() => invalidClient.CreateWorkflowAppRuntimeAsync(
                    new WorkflowAppRuntimeCreateRequest
                    {
                        ApplicationId = "workflow-app-draft",
                        WorkflowAppVersionId = "workflow-app-version-2"
                    })).ConfigureAwait(false);
            }

            AssertEqual(0, invalidHandler.CallCount, "invalid selectors must fail before HTTP transport");

            var versionHandler = new StubHandler(HttpStatusCode.Created, "{}");
            using (var versionClient = CreateClient(versionHandler))
            {
                await versionClient.CreateWorkflowAppRuntimeAsync(
                    new WorkflowAppRuntimeCreateRequest
                    {
                        ProjectId = "project-1",
                        WorkflowAppVersionId = "workflow-app-version-2",
                        DisplayName = "production"
                    }).ConfigureAwait(false);
            }

            var versionJson = JObject.Parse(versionHandler.LastRequestBody ?? string.Empty);
            AssertEqual("workflow-app-version-2", (string?)versionJson["workflow_app_version_id"], "version selector");
            Assert(versionJson["application_id"] == null, "version selector must omit application_id");

            var legacyHandler = new StubHandler(HttpStatusCode.Created, "{}");
            using (var legacyClient = CreateClient(legacyHandler))
            {
                await legacyClient.CreateWorkflowAppRuntimeAsync(
                    new WorkflowAppRuntimeCreateRequest
                    {
                        ProjectId = "project-1",
                        ApplicationId = "workflow-app-draft",
                        DisplayName = "legacy"
                    }).ConfigureAwait(false);
            }

            var legacyJson = JObject.Parse(legacyHandler.LastRequestBody ?? string.Empty);
            AssertEqual("workflow-app-draft", (string?)legacyJson["application_id"], "legacy selector");
            Assert(legacyJson["workflow_app_version_id"] == null, "legacy selector must omit workflow_app_version_id");
        }

        private static async Task VerifySelectVersionRequestAsync()
        {
            var invalidHandler = new StubHandler(HttpStatusCode.OK, "{}");
            using (var invalidClient = CreateClient(invalidHandler))
            {
                await AssertThrowsAsync<ArgumentException>(() =>
                    invalidClient.SelectWorkflowAppRuntimeVersionAsync(
                        "runtime-1",
                        new WorkflowAppRuntimeSelectVersionRequest())).ConfigureAwait(false);
                await AssertThrowsAsync<ArgumentOutOfRangeException>(() =>
                    invalidClient.SelectWorkflowAppRuntimeVersionAsync(
                        "runtime-1",
                        new WorkflowAppRuntimeSelectVersionRequest
                        {
                            WorkflowAppVersionId = "workflow-app-version-3",
                            ExpectedGeneration = -1
                        })).ConfigureAwait(false);
            }

            AssertEqual(0, invalidHandler.CallCount, "invalid version selection must not use HTTP transport");

            var handler = new StubHandler(HttpStatusCode.OK, "{}");
            using (var client = CreateClient(handler))
            {
                await client.SelectWorkflowAppRuntimeVersionAsync(
                    "runtime-1",
                    new WorkflowAppRuntimeSelectVersionRequest
                    {
                        WorkflowAppVersionId = "workflow-app-version-3",
                        ExpectedGeneration = 7,
                        AllowBreakingContract = true,
                        BreakingChangeReason = "approved"
                    }).ConfigureAwait(false);
            }

            AssertEqual(
                "http://127.0.0.1:5600/api/v1/workflows/app-runtimes/runtime-1/select-version",
                handler.LastRequestPath,
                "select-version path");
            var json = JObject.Parse(handler.LastRequestBody ?? string.Empty);
            AssertEqual("workflow-app-version-3", (string?)json["workflow_app_version_id"], "selected version");
            AssertEqual(7, (int?)json["expected_generation"], "expected generation");
            AssertEqual(true, (bool?)json["allow_breaking_contract"], "breaking contract flag");
            AssertEqual("approved", (string?)json["breaking_change_reason"], "breaking reason");
        }

        private static async Task VerifyVersionArchiveRestoreAsync()
        {
            var invalidHandler = new StubHandler(HttpStatusCode.OK, "{}");
            using (var invalidClient = CreateClient(invalidHandler))
            {
                await AssertThrowsAsync<ArgumentException>(() =>
                    invalidClient.ArchiveWorkflowAppVersionAsync(
                        "project-1",
                        "app-1",
                        "version-2",
                        new WorkflowAppVersionStateTransitionRequest
                        {
                            ExpectedState = "archived"
                        })).ConfigureAwait(false);
                await AssertThrowsAsync<ArgumentException>(() =>
                    invalidClient.RestoreWorkflowAppVersionAsync(
                        "project-1",
                        "app-1",
                        "version-2",
                        new WorkflowAppVersionStateTransitionRequest
                        {
                            ExpectedState = "published"
                        })).ConfigureAwait(false);
            }

            AssertEqual(0, invalidHandler.CallCount, "invalid version state CAS must not use HTTP transport");

            const string archivedVersionJson = @"{
                ""format_id"":""amvision.workflow-app-version.v1"",
                ""workflow_app_version_id"":""version-2"",
                ""project_id"":""project-1"",
                ""application_id"":""app-1"",
                ""version_number"":2,
                ""display_version"":""v2"",
                ""state"":""archived""
            }";
            var archiveHandler = new StubHandler(HttpStatusCode.OK, archivedVersionJson);
            WorkflowAppVersionResponse archivedVersion;
            using (var archiveClient = CreateClient(archiveHandler))
            {
                archivedVersion = await archiveClient.ArchiveWorkflowAppVersionResponseAsync(
                    "project one",
                    "app/one",
                    "version 2",
                    new WorkflowAppVersionStateTransitionRequest
                    {
                        ExpectedState = "published"
                    }).ConfigureAwait(false);
            }

            AssertEqual("POST", archiveHandler.LastRequestMethod, "archive HTTP method");
            AssertEqual(
                "http://127.0.0.1:5600/api/v1/workflows/projects/project%20one/applications/app%2Fone/versions/version%202/archive",
                archiveHandler.LastRequestPath,
                "archive path");
            AssertEqual(
                "published",
                (string?)JObject.Parse(archiveHandler.LastRequestBody ?? string.Empty)["expected_state"],
                "archive expected state");
            AssertEqual("version-2", archivedVersion.WorkflowAppVersionId, "archive response version");
            AssertEqual(2, archivedVersion.VersionNumber, "archive response number");
            AssertEqual("archived", archivedVersion.State, "archive response state");

            const string restoredVersionJson = @"{
                ""format_id"":""amvision.workflow-app-version.v1"",
                ""workflow_app_version_id"":""version-2"",
                ""project_id"":""project-1"",
                ""application_id"":""app-1"",
                ""version_number"":2,
                ""display_version"":""v2"",
                ""state"":""published""
            }";
            var restoreHandler = new StubHandler(HttpStatusCode.OK, restoredVersionJson);
            WorkflowAppVersionResponse restoredVersion;
            using (var restoreClient = CreateClient(restoreHandler))
            {
                restoredVersion = await restoreClient.RestoreWorkflowAppVersionResponseAsync(
                    "project-1",
                    "app-1",
                    "version-2",
                    new WorkflowAppVersionStateTransitionRequest
                    {
                        ExpectedState = "archived"
                    }).ConfigureAwait(false);
            }

            AssertEqual("POST", restoreHandler.LastRequestMethod, "restore HTTP method");
            AssertEqual(
                "http://127.0.0.1:5600/api/v1/workflows/projects/project-1/applications/app-1/versions/version-2/restore",
                restoreHandler.LastRequestPath,
                "restore path");
            AssertEqual(
                "archived",
                (string?)JObject.Parse(restoreHandler.LastRequestBody ?? string.Empty)["expected_state"],
                "restore expected state");
            AssertEqual("published", restoredVersion.State, "restore response state");
        }

        private static async Task VerifyRuntimeAndRevisionResponsesAsync()
        {
            const string runtimeJson = @"{
                ""format_id"":""amvision.workflow-app-runtime.v1"",
                ""workflow_runtime_id"":""runtime-1"",
                ""project_id"":""project-1"",
                ""application_id"":""app-1"",
                ""active_revision_id"":""revision-3"",
                ""desired_revision_id"":""revision-3"",
                ""revision_generation"":3,
                ""worker_instance_id"":""runtime-1-worker-epoch"",
                ""loaded_snapshot_fingerprint"":""sha256:runtime-fingerprint""
            }";
            var runtimeHandler = new StubHandler(HttpStatusCode.OK, runtimeJson);
            WorkflowAppRuntimeResponse runtime;
            using (var client = CreateClient(runtimeHandler))
            {
                runtime = await client.GetWorkflowAppRuntimeResponseAsync("runtime-1").ConfigureAwait(false);
            }

            AssertEqual("revision-3", runtime.ActiveRevisionId, "active revision");
            AssertEqual("revision-3", runtime.DesiredRevisionId, "desired revision");
            AssertEqual(3, runtime.RevisionGeneration, "runtime generation");
            AssertEqual("runtime-1-worker-epoch", runtime.WorkerInstanceId, "worker instance");
            AssertEqual("sha256:runtime-fingerprint", runtime.LoadedSnapshotFingerprint, "loaded fingerprint");

            const string revisionJson = @"{
                ""format_id"":""amvision.workflow-runtime-revision.v1"",
                ""workflow_runtime_revision_id"":""revision-3"",
                ""workflow_runtime_id"":""runtime-1"",
                ""generation"":3,
                ""workflow_app_version_id"":""workflow-app-version-3"",
                ""expected_snapshot_fingerprint"":""sha256:revision-fingerprint"",
                ""state"":""active""
            }";
            var revisionHandler = new StubHandler(HttpStatusCode.OK, revisionJson);
            WorkflowRuntimeRevisionResponse revision;
            using (var client = CreateClient(revisionHandler))
            {
                revision = await client.GetWorkflowRuntimeRevisionResponseAsync(
                    "runtime-1",
                    "revision-3").ConfigureAwait(false);
            }

            AssertEqual(3, revision.Generation, "revision generation");
            AssertEqual("workflow-app-version-3", revision.WorkflowAppVersionId, "revision version");
            AssertEqual("sha256:revision-fingerprint", revision.ExpectedSnapshotFingerprint, "revision fingerprint");
        }

        private static async Task VerifyRevisionPaginationAsync()
        {
            var handler = new StubHandler(HttpStatusCode.OK, "[]");
            using (var client = CreateClient(handler))
            {
                await client.ListWorkflowRuntimeRevisionResponsesAsync(
                    "runtime-1",
                    offset: 100,
                    limit: 50).ConfigureAwait(false);
            }

            AssertEqual(
                "http://127.0.0.1:5600/api/v1/workflows/app-runtimes/runtime-1/revisions?offset=100&limit=50",
                handler.LastRequestPath,
                "revision pagination path");
        }

        private static async Task VerifyRunResponseAsync()
        {
            const string runJson = @"{
                ""format_id"":""amvision.workflow-run.v1"",
                ""workflow_run_id"":""run-1"",
                ""workflow_runtime_id"":""runtime-1"",
                ""project_id"":""project-1"",
                ""application_id"":""app-1"",
                ""workflow_runtime_revision_id"":""revision-3"",
                ""workflow_app_version_id"":""workflow-app-version-3"",
                ""runtime_generation"":3,
                ""snapshot_fingerprint"":""sha256:run-fingerprint"",
                ""worker_instance_id"":""runtime-1-worker-epoch"",
                ""state"":""succeeded""
            }";
            var handler = new StubHandler(HttpStatusCode.OK, runJson);
            WorkflowRunResponse run;
            using (var client = CreateClient(handler))
            {
                run = await client.GetWorkflowRunResponseAsync("run-1").ConfigureAwait(false);
            }

            AssertEqual("revision-3", run.WorkflowRuntimeRevisionId, "run revision");
            AssertEqual("workflow-app-version-3", run.WorkflowAppVersionId, "run version");
            AssertEqual(3, run.RuntimeGeneration, "run generation");
            AssertEqual("sha256:run-fingerprint", run.SnapshotFingerprint, "run fingerprint");
            AssertEqual("runtime-1-worker-epoch", run.WorkerInstanceId, "run worker instance");
        }

        private static async Task VerifyConflictDetailsAsync()
        {
            const string conflictJson = @"{
                ""error"":{
                    ""code"":""RESOURCE_CONFLICT"",
                    ""message"":""runtime generation changed"",
                    ""details"":{
                        ""workflow_runtime_id"":""runtime-1"",
                        ""expected_generation"":2,
                        ""actual_generation"":3
                    }
                }
            }";
            var handler = new StubHandler(HttpStatusCode.Conflict, conflictJson);
            using (var client = CreateClient(handler))
            {
                try
                {
                    await client.GetWorkflowAppRuntimeResponseAsync("runtime-1").ConfigureAwait(false);
                    throw new InvalidOperationException("409 response must throw AMVisionApiException.");
                }
                catch (AMVisionApiException error)
                {
                    AssertEqual(HttpStatusCode.Conflict, error.StatusCode, "conflict status");
                    AssertEqual("RESOURCE_CONFLICT", error.ErrorCode, "conflict code");
                    AssertEqual(2, error.Details["expected_generation"].Value<int>(), "expected generation detail");
                    AssertEqual(3, error.Details["actual_generation"].Value<int>(), "actual generation detail");
                    AssertEqual("GET", error.HttpMethod, "conflict HTTP method");
                    AssertEqual(
                        "api/v1/workflows/app-runtimes/runtime-1",
                        error.RequestPath,
                        "conflict request path");
                    Assert(error.ResponseBody != null && error.ResponseBody.Contains("actual_generation"),
                        "conflict raw response must be retained");
                }
            }
        }

        private static AMVisionClient CreateClient(StubHandler handler, string baseUrl = "http://127.0.0.1:5600/")
        {
            var options = new AMVisionClientOptions
            {
                BaseApiUrl = baseUrl,
                AccessToken = "contract-test-token"
            };
            return new AMVisionClient(options, new HttpClient(handler));
        }

        private static async Task AssertThrowsAsync<TException>(Func<Task> action)
            where TException : Exception
        {
            try
            {
                await action().ConfigureAwait(false);
            }
            catch (TException)
            {
                return;
            }

            throw new InvalidOperationException("Expected exception: " + typeof(TException).Name);
        }

        private static void AssertThrows<TException>(Action action)
            where TException : Exception
        {
            try
            {
                action();
            }
            catch (TException)
            {
                return;
            }

            throw new InvalidOperationException("Expected exception: " + typeof(TException).Name);
        }

        private static void Assert(bool condition, string message)
        {
            if (!condition)
            {
                throw new InvalidOperationException(message);
            }
        }

        private static void AssertEqual<T>(T expected, T actual, string field)
        {
            if (!EqualityComparer<T>.Default.Equals(expected, actual))
            {
                throw new InvalidOperationException(
                    field + " mismatch. Expected: " + expected + "; actual: " + actual + ".");
            }
        }

        private sealed class TrackingMemoryStream : Stream
        {
            private readonly MemoryStream inner;

            internal TrackingMemoryStream(byte[] buffer)
            {
                inner = new MemoryStream(buffer, writable: false);
            }

            internal int ReadCount { get; private set; }

            internal bool Disposed { get; private set; }

            public override bool CanRead => inner.CanRead;

            public override bool CanSeek => inner.CanSeek;

            public override bool CanWrite => false;

            public override long Length => inner.Length;

            public override long Position
            {
                get => inner.Position;
                set => inner.Position = value;
            }

            public override void Flush()
            {
            }

            public override int Read(byte[] buffer, int offset, int count)
            {
                ReadCount++;
                return inner.Read(buffer, offset, count);
            }

            public override Task<int> ReadAsync(
                byte[] buffer,
                int offset,
                int count,
                CancellationToken cancellationToken)
            {
                ReadCount++;
                return inner.ReadAsync(buffer, offset, count, cancellationToken);
            }

            public override long Seek(long offset, SeekOrigin origin)
            {
                return inner.Seek(offset, origin);
            }

            public override void SetLength(long value)
            {
                throw new NotSupportedException();
            }

            public override void Write(byte[] buffer, int offset, int count)
            {
                throw new NotSupportedException();
            }

            protected override void Dispose(bool disposing)
            {
                Disposed = true;
                if (disposing) inner.Dispose();
                base.Dispose(disposing);
            }
        }

        private sealed class StubHandler : HttpMessageHandler
        {
            private readonly HttpStatusCode statusCode;
            private readonly string responseBody;

            internal StubHandler(HttpStatusCode statusCode, string responseBody)
            {
                this.statusCode = statusCode;
                this.responseBody = responseBody;
            }

            internal int CallCount { get; private set; }

            internal string? LastRequestPath { get; private set; }

            internal string? LastRequestMethod { get; private set; }

            internal string? LastRequestBody { get; private set; }

            protected override async Task<HttpResponseMessage> SendAsync(
                HttpRequestMessage request,
                CancellationToken cancellationToken)
            {
                CallCount++;
                LastRequestMethod = request.Method.Method;
                LastRequestPath = request.RequestUri?.AbsoluteUri;
                LastRequestBody = request.Content == null
                    ? null
                    : await request.Content.ReadAsStringAsync().ConfigureAwait(false);
                return new HttpResponseMessage(statusCode)
                {
                    Content = new StringContent(responseBody)
                };
            }
        }
    }
}
