namespace Shop.Application.Orders;

public interface IOrderService
{
    Task<Order[]> ListAsync();
    Task<Order> FindAsync(Guid id);
    Task SaveAsync(Guid id, UpdateOrder input);
}
