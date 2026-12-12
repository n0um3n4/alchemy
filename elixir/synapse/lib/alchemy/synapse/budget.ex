defmodule Alchemy.Synapse.Budget do
  @moduledoc false
  use GenServer

  def start_link(options), do: GenServer.start_link(__MODULE__, options)

  def reserve(owner, requirement), do: GenServer.call(owner, {:reserve, requirement})

  def snapshot(owner), do: GenServer.call(owner, :snapshot)

  @impl true
  def init(options) do
    models = Enum.sort_by(options.models, &{&1.latency_us, &1.digest})
    {:ok, Map.merge(options, %{models: models, reservations: %{}})}
  end

  @impl true
  def handle_call(:snapshot, _from, state) do
    reservations =
      Enum.map(state.reservations, fn {_ref, {_, model, bytes}} ->
        %{digest: model, bytes: bytes}
      end)

    {:reply, Enum.sort(reservations), state}
  end

  def handle_call({:reserve, requirement}, {pid, _}, state) do
    used = Enum.reduce(state.reservations, 0, fn {_, {_, _, bytes}}, total -> bytes + total end)
    free = min(state.capacity, state.headroom) - used

    if map_size(state.reservations) < state.slots and
         Enum.all?(state.reservations, fn {_, {owner, _, _}} -> owner != pid end) do
      claim(pid, state, select(state.models, state.approved, requirement, free))
    else
      {:reply, {:wait, :slots}, state}
    end
  end

  defp select(models, approved, %{role: role, context: context}, free) do
    Enum.find_value(models, fn model ->
      bytes = model.weights + model.runtime + model.cache_per_token * context + model.margin

      if bytes <= free and context <= model.context and role in model.roles and
           MapSet.member?(approved, model.digest),
         do: {model.digest, bytes}
    end)
  end

  defp claim(_pid, state, nil), do: {:reply, {:wait, :memory_or_model}, state}

  defp claim(pid, state, {digest, bytes}) do
    reference = Process.monitor(pid)
    reservations = Map.put(state.reservations, reference, {pid, digest, bytes})
    {:reply, {:ok, digest}, %{state | reservations: reservations}}
  end

  @impl true
  def handle_info({:DOWN, reference, :process, _, _}, state) do
    {:noreply, %{state | reservations: Map.delete(state.reservations, reference)}}
  end
end
