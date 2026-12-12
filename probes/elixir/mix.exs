defmodule Alchemy.StdioProbe.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_stdio_probe,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      deps: [
        {:alchemy_contracts, path: "../../elixir"},
        {:alchemy_mcp, path: "../../elixir/mcp"},
        {:anubis_mcp, "== 2.2.0"}
      ]
    ]
  end

  def application, do: [extra_applications: [:crypto]]
end
