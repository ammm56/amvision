param([int]$Index, [string]$Source, [string]$Review = '已生成，待逐图核对')
$ErrorActionPreference = 'Stop'
$designRoot = Join-Path $PSScriptRoot '../docs/design/frontend'
$requestRoot = Join-Path $designRoot 'prompts/标注修订20261202'
$outputRoot = Join-Path $designRoot 'generated/标注修订20261202'
[IO.Directory]::CreateDirectory($outputRoot) | Out-Null
$requests = Get-Content -LiteralPath (Join-Path $requestRoot '生成请求清单.json') -Raw | ConvertFrom-Json
$request = $requests.items[$Index]
if ($null -eq $request) { throw 'Unknown request index' }
$target = Join-Path $outputRoot $request.output_name
Copy-Item -LiteralPath $Source -Destination $target -Force
$bytes = [IO.File]::ReadAllBytes($target)
if ($bytes[0] -ne 137 -or $bytes[1] -ne 80) { throw 'Expected PNG' }
$widthBytes = $bytes[16..19]; [Array]::Reverse($widthBytes)
$heightBytes = $bytes[20..23]; [Array]::Reverse($heightBytes)
$pixels = @([BitConverter]::ToUInt32($widthBytes,0), [BitConverter]::ToUInt32($heightBytes,0))
$manifestPath = Join-Path $outputRoot '生成清单.json'
if (Test-Path -LiteralPath $manifestPath) { $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json } else { $manifest = [pscustomobject]@{date='2026-12-02';planned_images=70;images=0;status='逐图生成与复核中';retain_history=$false;items=@()} }
$item = [pscustomobject]@{scene_id=$request.scene_id;name=$request.name;theme=$request.theme;path=$request.output_name;actual_pixels=$pixels;target_viewport=$(if($request.scene_id -eq '20'){@(1366,768)}else{@(1920,1080)});sha256=(Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLower();bytes=$bytes.Length;tool='image_gen.imagegen';requested_model='GPT Image 2.5';actual_model=$null;model_note='内置工具未提供可核实模型名称';prompt=('../../prompts/标注修订20261202/'+$request.name+'.txt');actual_request=('../../prompts/标注修订20261202/'+$request.name+'.request.json');review=$Review;product_screenshot=$false}
$manifest.items = @($manifest.items | Where-Object { -not ($_.scene_id -eq $item.scene_id -and $_.theme -eq $item.theme) }) + @($item)
$manifest.items = @($manifest.items | Sort-Object scene_id, @{Expression={if($_.theme -eq '亮色'){0}else{1}}})
$manifest.images = $manifest.items.Count
[IO.File]::WriteAllText($manifestPath,($manifest | ConvertTo-Json -Depth 14),[Text.UTF8Encoding]::new($false))
Write-Output ($target + ' | ' + $manifest.images + '/70')
