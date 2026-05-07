param(
  [string]$GroupId = "glucose-care",
  [string]$Runtime = "codex"
)

$ErrorActionPreference = "Stop"

function Invoke-CCCC {
  param([string[]]$Args)
  Write-Host "cccc $($Args -join ' ')"
  & cccc @Args
}

Invoke-CCCC @("daemon", "start")

$groupsJson = & cccc groups
$groups = $groupsJson | ConvertFrom-Json
$group = $groups.result.groups | Where-Object { $_.title -eq $GroupId } | Select-Object -First 1

if (-not $group) {
  $createdJson = & cccc group create --title $GroupId --topic "Multi-agent glucose consultation"
  $created = $createdJson | ConvertFrom-Json
  $resolvedGroupId = $created.result.group_id
} else {
  $resolvedGroupId = $group.group_id
}

Write-Host "Resolved CCCC group: $GroupId -> $resolvedGroupId"
Invoke-CCCC @("attach", "--group", $resolvedGroupId, ".")
Invoke-CCCC @("group", "use", $resolvedGroupId)

$actors = @(
  @{ Id = "attending_doctor"; Title = "主治医生" },
  @{ Id = "metabolic_specialist"; Title = "代谢病医生" },
  @{ Id = "pharmacist"; Title = "药剂师" },
  @{ Id = "nutritionist"; Title = "营养师" }
)

foreach ($actor in $actors) {
  Invoke-CCCC @("actor", "add", $actor.Id, "--title", $actor.Title, "--runtime", $Runtime, "--group", $resolvedGroupId)
}

Invoke-CCCC @("group", "start")
Invoke-CCCC @("actor", "list", "--group", $resolvedGroupId)
