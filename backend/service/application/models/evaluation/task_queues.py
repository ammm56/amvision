"""评估任务的稳定队列名称，供提交服务和空闲 worker 共用。"""

CLASSIFICATION_EVALUATION_QUEUE_NAME = "classification-evaluations"
SEGMENTATION_EVALUATION_QUEUE_NAME = "segmentation-evaluations"
DETECTION_EVALUATION_QUEUE_NAME = "detection-evaluations"
POSE_EVALUATION_QUEUE_NAME = "pose-evaluations"
OBB_EVALUATION_QUEUE_NAME = "obb-evaluations"
DENSE_EVALUATION_QUEUE = "dense-model-evaluations"
ANOMALY_EVALUATION_QUEUE_NAME = "anomaly-evaluations"
