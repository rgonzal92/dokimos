using Shop.Domain;

namespace Shop.Application.Orders;

public abstract class OrderServiceBase : IOrderService
{
    public Task<Order[]> ListAsync() => Task.FromResult(Array.Empty<Order>());
    public abstract Task<Order> FindAsync(Guid id);
    public abstract Task SaveAsync(Guid id, UpdateOrder input);
}

public class OrderService : OrderServiceBase
{
    private readonly IRepository<Order> _store;

    public OrderService(IRepository<Order> store) => _store = store;

    public override async Task<Order> FindAsync(Guid id) => await _store.GetAsync(id);

    public override async Task SaveAsync(Guid id, UpdateOrder input)
    {
        CheckTotal(input);
        await _store.SaveAsync(input);
    }

    private static void CheckTotal(UpdateOrder input)
    {
        if (input.Total > 5000) throw new InvalidOperationException("Too large");
    }
}
