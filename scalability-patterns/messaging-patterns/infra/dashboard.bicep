// Deploys a pattern's Azure Monitor workbook, linked to the pattern's Application Insights resource.
// scripts/Deploy-Dashboard.ps1 passes the workbook JSON from patterns/<pattern>/dashboard/workbook.json.

@description('Pattern folder name, used in the workbook display name.')
param patternId string

@description('Resource ID of the pattern Application Insights resource.')
param appInsightsId string

@description('Workbook JSON content.')
param serializedData string

param location string = resourceGroup().location

resource workbook 'Microsoft.Insights/workbooks@2022-04-01' = {
  name: guid(resourceGroup().id, 'msgpat-workbook', patternId)
  location: location
  kind: 'shared'
  properties: {
    displayName: 'Messaging pattern - ${patternId}'
    category: 'workbook'
    sourceId: appInsightsId
    serializedData: serializedData
  }
}

output workbookId string = workbook.id
