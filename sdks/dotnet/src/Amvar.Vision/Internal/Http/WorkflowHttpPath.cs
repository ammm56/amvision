using System;
using System.Collections.Generic;
using System.Globalization;

namespace Amvar.Vision
{

    internal static class WorkflowHttpPath
    {
        internal static string NormalizeBaseApiUrl(string baseApiUrl)
        {
            // SDK 的相对路由已含 api/v1。兼容从前端复制的 API 地址，保留反向代理前缀。
            const string apiSuffix = "/api/v1";
            var trimmed = baseApiUrl.Trim().TrimEnd('/');
            if (trimmed.EndsWith(apiSuffix, StringComparison.Ordinal)
                && new Uri(trimmed, UriKind.Absolute).AbsolutePath.EndsWith(apiSuffix, StringComparison.Ordinal))
            {
                trimmed = trimmed.Substring(0, trimmed.Length - apiSuffix.Length);
            }
            return trimmed + "/";
        }

        internal static string WithQuery(string relativePath, params (string Name, object? Value)[] query)
        {
            var items = new List<string>();
            foreach (var (name, value) in query)
            {
                if (value is null)
                {
                    continue;
                }

                var text = value is bool boolValue
                    ? boolValue.ToString().ToLowerInvariant()
                    : Convert.ToString(value, CultureInfo.InvariantCulture);
                if (string.IsNullOrWhiteSpace(text))
                {
                    continue;
                }

                items.Add($"{Uri.EscapeDataString(name)}={Uri.EscapeDataString(text)}");
            }

            return items.Count == 0 ? relativePath : $"{relativePath}?{string.Join("&", items)}";
        }

        internal static string RequireId(string value, string paramName)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                throw new ArgumentException($"{paramName} cannot be empty.", paramName);
            }

            return value.Trim();
        }

        internal static string EncodePathSegment(string value)
        {
            return Uri.EscapeDataString(value);
        }
    }
}
