using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shop.Application.Orders;

namespace Shop.Api.Controllers;

public class OrdersController : ApiControllerBase
{
    private readonly IOrderService _orders;
    private readonly IMediator _mediator;

    public OrdersController(IOrderService orders, IMediator mediator)
    {
        _orders = orders;
        _mediator = mediator;
    }

    [AllowAnonymous]
    [HttpGet]
    public async Task<IActionResult> List() => Ok(await _orders.ListAsync());

    [HttpGet("active")]
    public async Task<IActionResult> Active() => Ok(await _orders.ListAsync());

    [Authorize(Roles = "Manager")]
    [HttpPut("{id:guid}")]
    public async Task<IActionResult> Update(Guid id, UpdateOrder input)
    {
        await _orders.SaveAsync(id, input);
        return NoContent();
    }

    [HttpPost("[action]")]
    public async Task<IActionResult> Cancel(CancelOrder command)
    {
        await _mediator.Send(command);
        return NoContent();
    }

    [HttpGet("{id:int}")]
    public IActionResult Legacy(int id) => NotFound();

    [HttpGet("~/health/{name?}")]
    public IActionResult Health(string name) => Ok();
}
