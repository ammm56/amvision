using System;
using System.Collections.Generic;

namespace Amvar.Vision
{

    /// <summary>
    /// 模型任务类型常量。
    /// </summary>
    public static class ModelTaskTypes
    {
        /// <summary>
        /// Detection 模型。
        /// </summary>
        public const string Detection = "detection";

        /// <summary>
        /// Classification 模型。
        /// </summary>
        public const string Classification = "classification";

        /// <summary>
        /// Segmentation 模型。
        /// </summary>
        public const string Segmentation = "segmentation";

        /// <summary>
        /// Pose 模型。
        /// </summary>
        public const string Pose = "pose";

        /// <summary>
        /// OBB 模型。
        /// </summary>
        public const string Obb = "obb";

        /// <summary>
        /// 工业异常检测模型。
        /// </summary>
        public const string Anomaly = "anomaly";

        private static readonly HashSet<string> AllowedValues = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            Detection,
            Classification,
            Segmentation,
            Pose,
            Obb,
            Anomaly
        };

        /// <summary>
        /// 异常检测使用部署时锁定的双阈值，请求只能调整灰区半宽。
        /// </summary>
        internal static void ValidateInferenceOptions(
            string taskType, double? grayZoneMargin, double? scoreThreshold, int? topK,
            double? maskThreshold, double? keypointConfidenceThreshold,
            IDictionary<string, object?>? extraOptions = null)
        {
            if (Normalize(taskType) != Anomaly)
            {
                if (grayZoneMargin.HasValue)
                    throw new InvalidOperationException("GrayZoneMargin is only supported for anomaly.");
                return;
            }

            if (grayZoneMargin.HasValue && !(grayZoneMargin.Value >= 0 && grayZoneMargin.Value <= 0.5))
                throw new InvalidOperationException("GrayZoneMargin must be between 0 and 0.5.");
            if (scoreThreshold.HasValue || maskThreshold.HasValue || keypointConfidenceThreshold.HasValue || topK.HasValue)
                throw new InvalidOperationException("Anomaly inference uses deployment thresholds and does not support TopK.");
            if (extraOptions == null) return;
            foreach (var key in extraOptions.Keys)
            {
                switch (key.Trim())
                {
                    case "threshold":
                    case "image_threshold":
                    case "pixel_threshold":
                    case "decision_threshold":
                    case "score_threshold":
                    case "mask_threshold":
                    case "anomaly_thresholds":
                    case "anomaly_thresholds_override":
                        throw new InvalidOperationException($"Anomaly inference does not allow overriding {key}.");
                }
            }
        }

        /// <summary>
        /// 校验并规范化模型任务类型。
        /// </summary>
        /// <param name="taskType">模型任务类型。</param>
        /// <returns>后端 API 使用的小写任务类型。</returns>
        public static string Normalize(string taskType)
        {
            if (string.IsNullOrWhiteSpace(taskType))
            {
                throw new ArgumentException("taskType cannot be empty.", nameof(taskType));
            }

            var normalized = taskType.Trim().ToLowerInvariant();
            if (!AllowedValues.Contains(normalized))
            {
                throw new ArgumentException($"Unsupported model task type: {taskType}.", nameof(taskType));
            }

            return normalized;
        }
    }
}
