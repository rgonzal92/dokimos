using Shop.Application.Orders;

namespace Shop.Tests;

public class FakeOrderService : IOrderService
{
    public Task<Order[]> ListAsync() => Task.FromResult(Array.Empty<Order>());
    public Task<Order> FindAsync(Guid id) => Task.FromResult(new Order());
    public Task SaveAsync(Guid id, UpdateOrder input) => Task.CompletedTask;
}
