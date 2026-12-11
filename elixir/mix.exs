defmodule Alchemy.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_contracts,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      deps: []
    ]
  end

  def application, do: [extra_applications: [:logger]]
end
