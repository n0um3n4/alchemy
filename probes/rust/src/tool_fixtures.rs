use std::collections::BTreeMap;

use alchemy_contracts::tool_failure::FailureCode;
use rmcp::{
    ErrorData,
    model::{CallToolRequestParams, CallToolResponse, CallToolResult, JsonObject, Tool},
};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::tool_failure;

#[derive(Deserialize)]
struct Catalog {
    #[serde(rename = "$defs")]
    definitions: JsonObject,
    tools: BTreeMap<String, JsonObject>,
}

#[derive(Deserialize)]
struct Results {
    #[serde(flatten)]
    catalog: Catalog,
    error: JsonObject,
}

#[derive(Deserialize)]
struct ResultExamples {
    tools: BTreeMap<String, Vec<JsonObject>>,
}

struct FixtureTool {
    descriptor: Tool,
    arguments: Vec<JsonObject>,
    result: JsonObject,
}

pub struct ToolFixtures {
    tools: BTreeMap<String, FixtureTool>,
}

impl ToolFixtures {
    pub fn load(row: usize) -> Result<Self, FailureCode> {
        let inputs: Catalog = decode(include_str!("../../../contracts/v1/tool-inputs.json"))?;
        let results: Results = decode(include_str!("../../../contracts/v1/tool-results.json"))?;
        let mut arguments: BTreeMap<String, Vec<JsonObject>> = decode(include_str!(
            "../../../contracts/v1/tool-input-examples.json"
        ))?;
        let examples: ResultExamples = decode(include_str!(
            "../../../contracts/v1/tool-result-examples.json"
        ))?;
        if examples.tools.values().all(|rows| row >= rows.len()) {
            return Err(FailureCode::InvalidInput);
        }

        let mut definitions = inputs.definitions.clone();
        definitions.extend(results.catalog.definitions);
        let mut tools = BTreeMap::new();
        for (name, mut input) in inputs.tools {
            let success = results
                .catalog
                .tools
                .get(&name)
                .ok_or(FailureCode::Internal)?;
            let rows = examples.tools.get(&name).ok_or(FailureCode::Internal)?;
            let result = rows
                .get(row)
                .or_else(|| rows.first())
                .ok_or(FailureCode::Internal)?;
            input.insert("$defs".into(), json!(inputs.definitions));
            let output = JsonObject::from_iter([
                ("type".into(), json!("object")),
                ("$defs".into(), json!(definitions)),
                ("oneOf".into(), json!([success, results.error])),
            ]);
            let descriptor = Tool::new(name.clone(), "Replay a fixed synthetic result.", input)
                .with_raw_output_schema(output.into());
            tools.insert(
                name.clone(),
                FixtureTool {
                    descriptor,
                    arguments: arguments.remove(&name).ok_or(FailureCode::Internal)?,
                    result: result.clone(),
                },
            );
        }
        Ok(Self { tools })
    }

    pub fn list(&self) -> Vec<Tool> {
        self.tools
            .values()
            .map(|fixture| fixture.descriptor.clone())
            .collect()
    }

    pub fn call(&self, request: CallToolRequestParams) -> Result<CallToolResponse, ErrorData> {
        let fixture = self
            .tools
            .get(request.name.as_ref())
            .ok_or_else(|| ErrorData::invalid_params("Unknown tool", None))?;
        if !fixture
            .arguments
            .contains(&request.arguments.unwrap_or_default())
        {
            return tool_failure(FailureCode::InvalidInput);
        }
        Ok(CallToolResult::structured(Value::Object(fixture.result.clone())).into())
    }
}

fn decode<T: serde::de::DeserializeOwned>(source: &str) -> Result<T, FailureCode> {
    serde_json::from_str(source).map_err(|_| FailureCode::Internal)
}
