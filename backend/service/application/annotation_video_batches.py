"""视频抽帧转受管图片批次的上传受理、任务提交与状态控制。"""

from pathlib import PureWindowsPath
from uuid import uuid4

from backend.contracts.annotation_video import VIDEO_EXTENSIONS, VideoExtractConfig
from backend.service.application.datasets.workspace_jobs import (
    WORKSPACE_QUEUE,
    DatasetWorkspaceJobs,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.project_mutation import ProjectMutationAdmissionService
from backend.service.application.tasks.task_service import (
    CreateTaskRequest,
    TaskQueueSubmission,
)


def _require_video_task(jobs: DatasetWorkspaceJobs, project_id: str, task_id: str):
    """校验项目级视频抽帧任务身份与操作类型。"""
    task = jobs.tasks.get_task(task_id).task
    if (
        task.task_kind != "annotation-workspace"
        or task.project_id != project_id
        or task.task_spec.get("operation") not in {"extract_video_frames", "derive_image_batch"}
    ):
        raise ResourceNotFoundError("找不到视频抽帧任务")
    return task


def submit_video_batch(
    factory,
    storage,
    project_id: str,
    actor: str,
    filename: str,
    stream,
    config: VideoExtractConfig,
) -> dict:
    """将视频流写入受管暂存区并提交后台抽帧任务。"""
    safe_name = PureWindowsPath(filename or "").name
    if not safe_name or len(safe_name) > 255:
        raise InvalidRequestError("视频文件名无效")
    ext = PureWindowsPath(safe_name).suffix.lower()
    if ext not in VIDEO_EXTENSIONS:
        raise InvalidRequestError("仅支持 MP4、AVI、MOV、MKV、WEBM 视频格式")

    task_id = f"task-video-{uuid4().hex[:20]}"
    staging_prefix = f"projects/{project_id}/annotation-video-staging/{task_id}"
    video_key = f"{staging_prefix}/source{ext}"
    jobs = DatasetWorkspaceJobs(factory, storage)

    with ProjectMutationAdmissionService(factory).operation(
        project_id=project_id,
        mutation_kind="annotation-video-upload",
        resource_id=task_id,
    ):
        try:
            size = storage.write_stream(
                video_key,
                stream,
                max_bytes=storage.settings.max_import_package_bytes,
            )
            if size <= 0:
                raise InvalidRequestError("视频文件内容为空")
            request = CreateTaskRequest(
                task_id=task_id,
                project_id=project_id,
                task_kind="annotation-workspace",
                display_name="视频抽帧生成图片批次",
                created_by=actor,
                task_spec={
                    "operation": "extract_video_frames",
                    "project_id": project_id,
                    "staging_prefix": staging_prefix,
                    "video_key": video_key,
                    "original_filename": safe_name,
                    "config": config.model_dump(mode="json"),
                    "actor": actor,
                },
                queue_submission=TaskQueueSubmission(queue_name=WORKSPACE_QUEUE),
            )
            created = jobs.tasks.create_task(request)
            return {"task_id": created.task_id, "state": created.state}
        except Exception:
            storage.delete_tree(staging_prefix)
            raise


def get_video_batch_operation(factory, storage, project_id: str, task_id: str) -> dict:
    """查询视频抽帧任务进度与最终受管图片批次信息。"""
    jobs = DatasetWorkspaceJobs(factory, storage)
    task = _require_video_task(jobs, project_id, task_id)
    return {
        "task_id": task.task_id,
        "state": task.state,
        "result": task.result,
        "progress": task.progress,
        "error": task.error_message,
    }


def cancel_video_batch_operation(
    factory, storage, project_id: str, task_id: str, actor: str
) -> dict:
    """请求取消尚未结束的视频抽帧任务。"""
    jobs = DatasetWorkspaceJobs(factory, storage)
    _require_video_task(jobs, project_id, task_id)
    result = jobs.tasks.cancel_task(task_id, cancelled_by=actor)
    return {"task_id": task_id, "state": result.task.state}


def submit_derived_batch(factory, storage, project_id, batch_id, actor, config):
    """提交确认过的帧保留和编辑操作，原始批次始终只读。"""
    from backend.service.application.annotation_image_batches import batch_archive

    with batch_archive(factory, storage, project_id, batch_id) as (_, members):
        ids = [edit.member_id for edit in config.members]
        if len(ids) != len(set(ids)) or max(ids) >= len(members):
            raise InvalidRequestError("保留的图片成员无效")
    task_id = f"task-frames-{uuid4().hex[:20]}"
    with ProjectMutationAdmissionService(factory).operation(project_id=project_id, mutation_kind="annotation-upload", resource_id=task_id):
        task = DatasetWorkspaceJobs(factory, storage).tasks.create_task(CreateTaskRequest(
            task_id=task_id, project_id=project_id, task_kind="annotation-workspace",
            display_name="整理抽帧图片", created_by=actor,
            task_spec={"operation": "derive_image_batch", "project_id": project_id,
                       "image_batch_id": batch_id, "config": config.model_dump(mode="json")},
            queue_submission=TaskQueueSubmission(queue_name=WORKSPACE_QUEUE),
        ))
    return {"task_id": task.task_id, "state": task.state}
