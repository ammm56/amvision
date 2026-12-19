using Amvar.Launcher.Core.Abstractions;
using Amvar.Launcher.Core.Configuration;
using Amvar.Launcher.Core.Lifecycle;
using Amvar.Launcher.Core.Runtime;

namespace Amvar.Launcher.Core.Application;

/// <summary>串行连接流程；外部服务只观察，本次创建任务才具备停止权限。</summary>
public sealed class BackendSessionController(IServiceProbe probe, IStackController stack, TimeProvider clock)
{
    public bool OwnsService => stack.HasOwnedSession;

    public async Task ConnectAsync(LauncherSettings settings, ProjectInstallation installation,
        Action<BackendPhase, string?, TimeSpan, bool> report, CancellationToken token)
    {
        var started = clock.GetTimestamp();
        if (!settings.ManageService) return;
        while (true)
        {
            token.ThrowIfCancellationRequested();
            var ownsService = OwnsService;
            var result = ownsService ? null : await probe.ProbeAsync(token);
            if (result?.Kind == ProbeKind.Available) return;
            var observation = await stack.ObserveAsync(installation, token);
            if (observation.Phase == StackPhase.Failed)
                throw new InvalidOperationException(observation.Error ?? "视觉服务启动失败。");
            var inProgress = observation.Phase is StackPhase.Starting or StackPhase.Stopping or StackPhase.Recovering or StackPhase.Degraded;
            if (ownsService && (observation.Phase is StackPhase.WorkspaceReady or StackPhase.Running) &&
                (await probe.ProbeAsync(token)).Kind == ProbeKind.Available) return;

            if (observation.Phase == StackPhase.Absent)
            {
                if (ownsService) throw new InvalidOperationException("本次启动的服务已结束，请检查日志。");
                if (result?.Kind == ProbeKind.NotListening) await stack.StartAsync(installation, token);
                else throw new InvalidOperationException(result?.Error ?? "服务正在运行但页面不可访问。");
            }
            else if (!inProgress && !ownsService)
                throw new InvalidOperationException(result?.Error ?? "服务正在运行但页面不可访问。");

            var elapsed = clock.GetElapsedTime(started);
            var expired = elapsed >= settings.StartupTimeout;
            report(BackendPhase.Starting, expired ? "启动等待时间较长，可继续等待或查看日志。" : null, elapsed, expired);
            if (expired) return;
            await Task.Delay(TimeSpan.FromMilliseconds(OwnsService ? 250 : 1000), clock, token);
        }
    }

    public Task<StackStopResult> StopAsync(CancellationToken token) =>
        OwnsService ? stack.StopAsync(token) : Task.FromResult(new StackStopResult(true));

    public async Task ObserveAsync(ProjectInstallation installation,
        Action<BackendPhase, string?> report, CancellationToken token)
    {
        // 只观察；恢复唯一执行者是 Python Supervisor，外部服务始终不接管。
        var consecutiveFailures = 0;
        while (true)
        {
            await Task.Delay(TimeSpan.FromSeconds(2), clock, token);
            try
            {
                if (OwnsService)
                {
                    var state = await stack.ObserveAsync(installation, token);
                    if (state.Phase is not (StackPhase.Running or StackPhase.WorkspaceReady))
                    {
                        consecutiveFailures = 0;
                        report(state.Phase == StackPhase.Failed ? BackendPhase.Faulted :
                            state.Phase == StackPhase.Degraded ? BackendPhase.Checking : BackendPhase.Unavailable,
                            state.Error ?? (state.Phase == StackPhase.Recovering ? "视觉服务正在恢复。" : "视觉服务暂不可用。"));
                        continue;
                    }
                }
                var result = await probe.ProbeLivenessAsync(token);
                consecutiveFailures = result.Kind == ProbeKind.Available ? 0 : Math.Min(3, consecutiveFailures + 1);
                report(result.Kind == ProbeKind.Available ? BackendPhase.Connected :
                    consecutiveFailures < 3 ? BackendPhase.Checking : BackendPhase.Unavailable,
                    result.Kind == ProbeKind.Available ? null : result.Error ?? "视觉服务连接已中断。");
            }
            catch (Exception ex) when (ex is not OperationCanceledException || !token.IsCancellationRequested)
            {
                consecutiveFailures = Math.Min(3, consecutiveFailures + 1);
                report(consecutiveFailures < 3 ? BackendPhase.Checking : BackendPhase.Unavailable,
                    "无法读取视觉服务状态：" + ex.Message);
            }
        }
    }
}
